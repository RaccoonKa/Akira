import ast
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _run_git(cwd: Path, args: list[str], extra_env: dict[str, str] | None = None) -> str:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        env=env,
    )
    return proc.stdout.strip()


def _init_test_repo(repo_dir: Path, branch_name: str = "main") -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _run_git(repo_dir, ["init", "-b", branch_name])
    _run_git(repo_dir, ["config", "user.name", "Test Runner"])
    _run_git(repo_dir, ["config", "user.email", "runner@example.com"])


class TestGitCommitMemory(unittest.TestCase):
    def test_01_no_comments_b006_or_todos(self):
        target_files = [
            ROOT_DIR / "core" / "system" / "git_commit_memory.py",
            ROOT_DIR / "services" / "ide_bridge_server.py",
            Path(__file__),
        ]
        todo_marker = "TO" + "DO"
        for path in target_files:
            src = path.read_text(encoding="utf-8")
            tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
            comments = [tok for tok in tokens if tok.type == tokenize.COMMENT]
            self.assertEqual(comments, [], f"Unexpected comments in {path}: {comments}")
            if path.name != "ide_bridge_server.py":
                self.assertNotIn(todo_marker, src, f"Unexpected marker in {path}")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    defaults = list(node.args.defaults) + [
                        d for d in node.args.kw_defaults if d is not None
                    ]
                    for default_node in defaults:
                        self.assertNotIsInstance(
                            default_node,
                            (ast.List, ast.Dict, ast.Set),
                            f"B006 mutable default in {path}:{node.lineno} {node.name}",
                        )

    @unittest.skipIf(shutil.which("git") is None, "git binary not installed")
    def test_02_ring_buffer_50_commits_seq_shift_multi_repo_and_amend(self):
        from core.system.git_commit_memory import (
            MAX_TRACKED_COMMITS,
            REQUIRED_COMMIT_FIELDS,
            scan_git_commits_with_diff,
        )

        self.assertEqual(MAX_TRACKED_COMMITS, 50)

        with tempfile.TemporaryDirectory(prefix="akira_git_mem_") as tmp:
            tmp_path = Path(tmp)
            repo_a = tmp_path / "repo_alpha"
            repo_b = tmp_path / "repo_beta"
            storage_file = tmp_path / "data" / "git_commits.json"

            _init_test_repo(repo_a, branch_name="sources")
            _init_test_repo(repo_b, branch_name="feature")

            base_ts = 1796000000

            for i in range(1, 56):
                target_file = repo_a / f"file_{i}.py"
                target_file.write_text(f"VALUE = {i}\n", encoding="utf-8")
                _run_git(repo_a, ["add", str(target_file.name)])
                ts_str = f"{base_ts + i * 10} +0000"
                env = {"GIT_AUTHOR_DATE": ts_str, "GIT_COMMITTER_DATE": ts_str}
                if i == 55:
                    _run_git(
                        repo_a,
                        [
                            "commit",
                            "--author=Svetozar <svetozar@example.com>",
                            "-m",
                            "feat(core): co-authored commit 55",
                            "-m",
                            "Co-authored-by: Akira <362359100+akira-mira@users.noreply.github.com>",
                        ],
                        extra_env=env,
                    )
                else:
                    _run_git(
                        repo_a,
                        [
                            "commit",
                            "--author=Akira <362359100+akira-mira@users.noreply.github.com>",
                            "-m",
                            f"feat(alpha): commit {i:02d}",
                        ],
                        extra_env=env,
                    )

            other_file = repo_a / "outsider.txt"
            other_file.write_text("unrelated\n", encoding="utf-8")
            _run_git(repo_a, ["add", "outsider.txt"])
            _run_git(
                repo_a,
                [
                    "commit",
                    "--author=Random Contributor <other@example.org>",
                    "-m",
                    "chore: unrelated contributor commit",
                ],
                extra_env={"GIT_AUTHOR_DATE": f"{base_ts + 560} +0000", "GIT_COMMITTER_DATE": f"{base_ts + 560} +0000"},
            )

            commits, new_commits, changed = scan_git_commits_with_diff(
                repo_paths=[repo_a],
                limit=50,
                storage_path=storage_file,
            )

            self.assertTrue(changed)
            self.assertEqual(len(commits), 50)
            self.assertEqual(len(new_commits), 50)
            self.assertEqual([c["seq_num"] for c in commits], list(range(1, 51)))
            self.assertEqual(commits[0]["subject"], "feat(core): co-authored commit 55")
            self.assertEqual(commits[-1]["subject"], "feat(alpha): commit 06")
            self.assertFalse(any("unrelated contributor" in c["subject"] for c in commits))

            for entry in commits:
                for req_field in REQUIRED_COMMIT_FIELDS:
                    self.assertIn(req_field, entry)
                self.assertEqual(len(entry["short_hash"]), 7)
                self.assertEqual(entry["repo_name"], "repo_alpha")
                self.assertEqual(entry["branch"], "sources")
                self.assertGreaterEqual(entry["files_changed"], 1)

            old_second_hash = commits[1]["hash"]
            extra_b = repo_a / "file_56.py"
            extra_b.write_text("VALUE = 56\n", encoding="utf-8")
            _run_git(repo_a, ["add", "file_56.py"])
            _run_git(
                repo_a,
                [
                    "commit",
                    "--author=Akira <362359100+akira-mira@users.noreply.github.com>",
                    "-m",
                    "feat(alpha): initial 56 before amend",
                ],
                extra_env={"GIT_AUTHOR_DATE": f"{base_ts + 600} +0000", "GIT_COMMITTER_DATE": f"{base_ts + 600} +0000"},
            )
            pre_amend_commits, pre_new, _ = scan_git_commits_with_diff(
                repo_paths=[repo_a],
                limit=50,
                storage_path=storage_file,
            )
            self.assertEqual(len(pre_new), 1)
            hash_before_amend = pre_amend_commits[0]["hash"]

            (repo_a / "file_56_extra.py").write_text("VALUE = 560\n", encoding="utf-8")
            _run_git(repo_a, ["add", "file_56_extra.py"])
            _run_git(
                repo_a,
                [
                    "commit",
                    "--amend",
                    "--author=Akira <362359100+akira-mira@users.noreply.github.com>",
                    "-m",
                    "feat(alpha): amended commit 56",
                ],
                extra_env={"GIT_AUTHOR_DATE": f"{base_ts + 605} +0000", "GIT_COMMITTER_DATE": f"{base_ts + 605} +0000"},
            )

            amended_commits, amended_new, amended_changed = scan_git_commits_with_diff(
                repo_paths=[repo_a],
                limit=50,
                storage_path=storage_file,
            )
            self.assertTrue(amended_changed)
            self.assertEqual(len(amended_commits), 50)
            self.assertEqual([c["seq_num"] for c in amended_commits], list(range(1, 51)))
            self.assertEqual(amended_commits[0]["subject"], "feat(alpha): amended commit 56")
            self.assertEqual(amended_commits[0]["files_changed"], 2)
            self.assertEqual(amended_commits[1]["subject"], "feat(core): co-authored commit 55")
            self.assertEqual(amended_commits[2]["hash"], old_second_hash)
            self.assertNotIn(hash_before_amend, [c["hash"] for c in amended_commits])
            self.assertEqual(len(amended_new), 1)

            beta_file = repo_b / "beta.py"
            beta_file.write_text("BETA = 1\n", encoding="utf-8")
            _run_git(repo_b, ["add", "beta.py"])
            _run_git(
                repo_b,
                [
                    "commit",
                    "--author=Akira <362359100+akira-mira@users.noreply.github.com>",
                    "-m",
                    "feat(beta): multi-repo top commit",
                ],
                extra_env={"GIT_AUTHOR_DATE": f"{base_ts + 700} +0000", "GIT_COMMITTER_DATE": f"{base_ts + 700} +0000"},
            )

            merged_commits, merged_new, merged_changed = scan_git_commits_with_diff(
                repo_paths=[repo_a, repo_b],
                limit=50,
                storage_path=storage_file,
            )
            self.assertTrue(merged_changed)
            self.assertEqual(len(merged_commits), 50)
            self.assertEqual([c["seq_num"] for c in merged_commits], list(range(1, 51)))
            self.assertEqual(merged_commits[0]["repo_name"], "repo_beta")
            self.assertEqual(merged_commits[0]["branch"], "feature")
            self.assertEqual(merged_commits[1]["repo_name"], "repo_alpha")
            self.assertEqual(len(merged_new), 1)
            self.assertEqual(len({c["hash"] for c in merged_commits}), 50)

            saved_disk = json.loads(storage_file.read_text(encoding="utf-8"))
            self.assertEqual(len(saved_disk["commits"]), 50)

    def test_03_compact_12_commit_prompt_block_and_llm_provider_integration(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from core.system.git_commit_memory import build_commits_prompt_block

        with tempfile.TemporaryDirectory(prefix="akira_git_prompt_") as tmp:
            storage_file = Path(tmp) / "git_commits.json"
            self.assertEqual(build_commits_prompt_block(limit=12, storage_path=storage_file), "")

            fake_commits = [
                {
                    "seq_num": i,
                    "hash": f"{i:040x}",
                    "short_hash": f"{i:07x}",
                    "repo_name": "Akira",
                    "branch": "sources",
                    "author_name": "Akira",
                    "subject": f"commit subject number {i:02d}",
                    "files_changed": i,
                    "committed_at": 1796500000 - i * 60,
                }
                for i in range(1, 31)
            ]
            storage_file.write_text(
                json.dumps({"version": 1, "commits": fake_commits}, ensure_ascii=False),
                encoding="utf-8",
            )

            block = build_commits_prompt_block(limit=12, storage_path=storage_file)
            self.assertIn("СВЕЖИЕ GIT-КОММИТЫ АКИРЫ (последние 12)", block)
            self.assertIn("#1 [0000001] Akira/sources", block)
            self.assertIn("commit subject number 12", block)
            self.assertNotIn("commit subject number 13", block)

            provider = LLMProvider.__new__(LLMProvider)

            class _FakeLore:
                def get_relevant_lore(self, _text):
                    return ""

            class _FakeMemory:
                def get_memory_context(self):
                    return ""

            provider.lore_rag = _FakeLore()
            provider.memory = _FakeMemory()

            with patch("core.system.activity_tracker.activity_tracker.get_recent_summary_text", return_value=""), \
                    patch("core.system.git_commit_memory.build_commits_prompt_block", return_value=block) as mock_block:
                dyn = provider._get_dynamic_context_prompt("что ты недавно коммитила?", source="compact")
                mock_block.assert_called_once_with(limit=12)
                self.assertIn("commit subject number 01", dyn)
                self.assertIn("commit subject number 12", dyn)

    def test_04_ide_bridge_workspace_extraction_and_git_refresh_trigger(self):
        from services.ide_bridge_server import (
            IdeBridgeServer,
            extract_workspace_paths_from_payload,
            should_refresh_commits_for_request,
        )

        with tempfile.TemporaryDirectory(prefix="akira_ide_ws_") as tmp:
            ws_dir = Path(tmp).resolve()
            payload = {
                "model": "akira-auto",
                "cwd": str(ws_dir),
                "messages": [
                    {"role": "system", "content": f"Active workspace: {ws_dir}"},
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "type": "function",
                                "function": {"name": "run_cmd", "arguments": json.dumps({"cmd": "git commit -m test"})},
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": "1", "content": "[sources abc1234] commit ok"},
                ],
            }
            extracted = extract_workspace_paths_from_payload(payload)
            self.assertIn(str(ws_dir), extracted)
            self.assertTrue(should_refresh_commits_for_request(payload, response_has_tools=False))
            self.assertFalse(
                should_refresh_commits_for_request(
                    {"messages": [{"role": "user", "content": "привет, как дела?"}]},
                    response_has_tools=False,
                )
            )

            srv = IdeBridgeServer()
            pushed = []
            fake_commit = {
                "seq_num": 1,
                "hash": "a" * 40,
                "short_hash": "a" * 7,
                "repo_name": ws_dir.name,
                "branch": "main",
                "author_name": "Akira",
                "subject": "feat: ide commit",
                "files_changed": 1,
                "committed_at": 1796500100,
            }
            with patch(
                "services.ide_bridge_server.scan_git_commits_with_diff",
                return_value=([fake_commit], [fake_commit], True),
            ) as mock_scan, patch(
                "services.telegram.telegram_bot.push_git_commits_to_server",
                side_effect=lambda commits, force=True: pushed.append((commits, force)) or True,
            ):
                scheduled = srv._schedule_git_commit_refresh(
                    repo_paths=[str(ws_dir)],
                    reason="test",
                    force=True,
                )
                self.assertTrue(scheduled)
                deadline = 2.0
                elapsed = 0.0
                while srv._git_refresh_inflight and elapsed < deadline:
                    import time
                    time.sleep(0.02)
                    elapsed += 0.02
                import time
                time.sleep(0.05)

            mock_scan.assert_called_once()
            self.assertEqual(len(pushed), 1)
            self.assertEqual(pushed[0][0], [fake_commit])
            self.assertTrue(pushed[0][1])

    def test_05_memory_subdir_and_legacy_migration(self):
        from core.system.git_commit_memory import GitCommitMemory

        with tempfile.TemporaryDirectory(prefix="akira_git_mig_") as tmp:
            tmp_path = Path(tmp)
            legacy_file = tmp_path / "git_commits.json"
            payload = {
                "version": 1,
                "commits": [
                    {
                        "seq_num": 1,
                        "hash": "b" * 40,
                        "short_hash": "b" * 7,
                        "repo_name": "Akira",
                        "branch": "sources",
                        "author_name": "Akira",
                        "subject": "migrated commit",
                        "files_changed": 1,
                        "committed_at": 1796500200,
                    }
                ],
            }
            legacy_file.write_text(json.dumps(payload), encoding="utf-8")
            mem = GitCommitMemory()
            with patch(
                "core.system.git_commit_memory.get_user_data_path",
                side_effect=lambda *parts: str(tmp_path.joinpath(*parts)),
            ):
                resolved = mem.get_storage_path()
                self.assertTrue(str(resolved).endswith(os.path.join("memory", "git_commits.json")))
                self.assertTrue(resolved.exists())
                self.assertFalse(legacy_file.exists())
                loaded = mem.get_commits()
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0]["subject"], "migrated commit")

    def test_06_scan_handles_missing_git_binary_gracefully(self):
        from core.system.git_commit_memory import scan_git_commits

        with tempfile.TemporaryDirectory(prefix="akira_git_missing_") as tmp:
            tmp_path = Path(tmp)
            fake_repo = tmp_path / "repo_no_git"
            (fake_repo / ".git").mkdir(parents=True)
            storage_file = tmp_path / "memory" / "git_commits.json"

            with patch(
                "core.system.git_commit_memory.subprocess.run",
                side_effect=FileNotFoundError("git binary not found"),
            ):
                result = scan_git_commits(
                    repo_paths=[fake_repo],
                    limit=50,
                    storage_path=storage_file,
                )

            self.assertEqual(result, [])


if __name__ == "__main__":
    unittest.main()
