"""Unit tests for the Fastly self-learning Windows computer agent."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastly_agent.learner.engine import LearningEngine
from fastly_agent.learner.export_sft import export_verified_sft
from fastly_agent.llm import (
    LlmResponse,
    ToolCall,
    build_stable_system_prompt,
    choose_loop_passes,
    parse_tool_calls_from_text,
)
from fastly_agent.memory.store import MemoryStore
from fastly_agent.runner import AgentRunner
from fastly_agent.swm import SymbolicWorldModel, compile_trajectory_skill, validate_skill_code
from fastly_agent.tools.desktop import DesktopTools
from fastly_agent.tools.files import FileTools
from fastly_agent.tools.shell import ShellTool


class FakeClient:
    def __init__(self, responses: list[LlmResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[list[dict[str, str]]] = []
        self.max_loop_passes = 3

    def chat(self, messages, **_kwargs) -> LlmResponse:
        self.calls.append(messages)
        return self._responses.pop(0)


class TestFastlyAgent(unittest.TestCase):
    def test_parse_tool_calls_and_prefix_prompt(self) -> None:
        raw = 'Thinking briefly.\n<tool_call>{"name": "file_read", "arguments": {"path": "a.txt"}}</tool_call>'
        cleaned, calls = parse_tool_calls_from_text(raw)
        self.assertEqual(cleaned, "Thinking briefly.")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "file_read")
        self.assertEqual(calls[0].arguments, {"path": "a.txt"})

        p1 = build_stable_system_prompt("BASE", "DIGEST", [{"status": "verified", "title": "T", "procedure": "P"}])
        p2 = build_stable_system_prompt("BASE", "DIGEST", [{"status": "verified", "title": "T", "procedure": "P"}])
        self.assertEqual(p1, p2)
        self.assertTrue(p1.startswith("BASE\n\n## Persistent Memory Digest\nDIGEST"))
        self.assertEqual(choose_loop_passes(consecutive_errors=0, max_passes=3), 1)
        self.assertEqual(choose_loop_passes(consecutive_errors=2, max_passes=3), 3)

    def test_shell_safety_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sh = ShellTool(Path(td))
            res = sh.run("Remove-Item -Recurse -Force C:\\")
            self.assertFalse(res.ok)
            self.assertTrue(res.blocked)
            ok = sh.run("Write-Output 'fastly-ok'")
            self.assertTrue(ok.ok)
            self.assertIn("fastly-ok", ok.stdout)

    def test_file_tools_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ft = FileTools(Path(td))
            ft.write_file("sub/note.txt", "hello world\nsecond line\n")
            r = ft.read_file("sub/note.txt")
            self.assertTrue(r["ok"])
            self.assertIn("hello world", r["content"])
            rep = ft.replace_text("sub/note.txt", "world", "fastly")
            self.assertTrue(rep["ok"])
            hits = ft.search_text("fastly")
            self.assertEqual(len(hits["hits"]), 1)
            with self.assertRaises(PermissionError):
                ft.read_file("..\\..\\Windows\\System32\\drivers\\etc\\hosts")

    def test_memory_promotion_demotion_and_sft_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = MemoryStore(Path(td) / "mem.sqlite3")
            try:
                engine = LearningEngine(store, Path(td) / "MEMORY_DIGEST.md")
                sk = store.upsert_skill("ps-json", "Parse JSON in PowerShell", "powershell json", "Use ConvertFrom-Json", succeeded=True)
                self.assertEqual(sk["status"], "verified")
                store.upsert_skill("ps-json", "Parse JSON in PowerShell", "powershell json", "Use ConvertFrom-Json", succeeded=True)
                sk3 = store.upsert_skill("ps-json", "Parse JSON in PowerShell", "powershell json", "Use ConvertFrom-Json", succeeded=True)
                self.assertEqual(sk3["status"], "core")

                found = store.search_skills("json powershell")
                self.assertTrue(found and found[0]["slug"] == "ps-json")

                engine.reflect_episode(
                    task_id="demo",
                    goal="List json files",
                    success=True,
                    tool_runs=[
                        {"tool_name": "shell_run", "ok": False, "result_preview": "not found"},
                        {"tool_name": "dir_list", "ok": True, "result_preview": "ok"},
                    ],
                    applied_skill_slugs=["ps-json"],
                )
                digest = engine.read_digest()
                self.assertIn("Parse JSON in PowerShell", digest)
                self.assertIn("Anti-Patterns", digest)

                store.record_episode(
                    task_id="demo",
                    goal="List json files",
                    success=True,
                    steps=2,
                    duration_s=1.2,
                    cached_tokens=100,
                    prompt_tokens=200,
                    summary="done",
                    transcript=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "ok"}],
                )
                out_jsonl = Path(td) / "sft.jsonl"
                n = export_verified_sft(store, out_jsonl)
                self.assertEqual(n, 1)
                row = json.loads(out_jsonl.read_text(encoding="utf-8").strip())
                self.assertEqual(row["task_id"], "demo")
            finally:
                store.close()

    def test_runner_plan_act_verify_and_loop_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            (ws / "secret.txt").write_text("TOKEN=FASTLY-99", encoding="utf-8")
            fake = FakeClient([
                LlmResponse(text="Reading file", tool_calls=[ToolCall("1", "file_read", {"path": "secret.txt"})], prompt_tokens=120, cached_tokens=80, completion_tokens=16, decode_tps=55.0),
                LlmResponse(text="FINAL: FASTLY-99", tool_calls=[], prompt_tokens=160, cached_tokens=120, completion_tokens=8, decode_tps=60.0),
            ])
            runner = AgentRunner(ws, Path(td) / "state", fake)  # type: ignore[arg-type]
            try:
                res = runner.run_task("Read secret.txt and report token", task_id="read_secret", verifier=lambda ans, _tr: "FASTLY-99" in ans)
                self.assertTrue(res.success)
                self.assertEqual(res.steps, 2)
                self.assertGreater(res.cached_tokens, 0)
                self.assertTrue((Path(td) / "state" / "MEMORY_DIGEST.md").exists())
            finally:
                runner.close()

    def test_swm_ast_sandbox_blocks_unsafe_code(self) -> None:
        bad_cases = [
            "import os\ndef run(ctx):\n    return {'ok': True}\n",
            "from subprocess import Popen\ndef run(ctx):\n    return {'ok': True}\n",
            "def run(ctx):\n    return open('x.txt').read()\n",
            "def run(ctx):\n    return eval('1+1')\n",
            "def run(ctx):\n    return ().__class__.__bases__\n",
            "def helper(ctx):\n    return {'ok': True}\n",
            "def run():\n    return {'ok': True}\n",
        ]
        for code in bad_cases:
            ok, msg = validate_skill_code(code)
            self.assertFalse(ok, f"Expected sandbox to reject: {code!r} (got {msg})")

        good = "import json\ndef run(ctx, path='metrics.json'):\n    return ctx.parse_json(path)\n"
        ok, msg = validate_skill_code(good)
        self.assertTrue(ok, msg)

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            res = swm.save_skill("evil", "Unsafe test skill", "import os\ndef run(ctx):\n    return {'ok': True}\n")
            self.assertFalse(res["ok"])

    def test_swm_environment_map_structural_compression(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            (ws / "metrics.json").write_text(json.dumps({"tps": 64.2, "node": "secret-val"}), encoding="utf-8")
            (ws / "config.ini").write_text("[engine]\nctx=1048576\nkv=q4\n", encoding="utf-8")
            (ws / "code.py").write_text("class Engine:\n    pass\n\ndef add(a, b):\n    return a + b\n", encoding="utf-8")
            (ws / "app.log").write_text("INFO start\nERROR E42\n", encoding="utf-8")
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            updated = swm.observe_tool_runs([
                {"tool_name": "file_read", "args": {"path": "metrics.json"}, "ok": True},
                {"tool_name": "file_read", "args": {"path": "config.ini"}, "ok": True},
                {"tool_name": "file_read", "args": {"path": "code.py"}, "ok": True},
                {"tool_name": "file_read", "args": {"path": "app.log"}, "ok": True},
                {"tool_name": "dir_list", "args": {"path": "."}, "ok": True, "payload": {"entries": [{"name": "metrics.json", "is_dir": False}]}},
                {"tool_name": "desktop_screen_size", "args": {}, "ok": True, "payload": {"width": 1920, "height": 1080}},
            ])
            self.assertEqual(updated, 6)
            env_paths = swm.env_map["paths"]
            self.assertIn("node", env_paths["metrics.json"]["schema"])
            self.assertIn("tps", env_paths["metrics.json"]["schema"])
            self.assertNotIn("secret-val", env_paths["metrics.json"]["schema"])
            self.assertNotIn("64.2", env_paths["metrics.json"]["schema"])
            self.assertIn("ini [engine]", env_paths["config.ini"]["schema"])
            self.assertIn("Engine", env_paths["code.py"]["schema"])
            self.assertIn("add", env_paths["code.py"]["schema"])
            self.assertIn("ERROR", env_paths["app.log"]["schema"])
            self.assertEqual(swm.env_map["system"]["screen"], "1920x1080")

    def test_swm_causal_rules_refinement_and_demotion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            r1 = swm.upsert_rule("custom_io", "fs", "Need JSON", "Use parse_json", "Dict returned", confirmed=True)
            self.assertEqual(r1["status"], "verified")
            swm.upsert_rule("custom_io", "fs", "Need JSON", "Use parse_json", "Dict returned", confirmed=True)
            r3 = swm.upsert_rule("custom_io", "fs", "Need JSON", "Use parse_json", "Dict returned", confirmed=True)
            self.assertEqual(r3["status"], "core")

            swm.upsert_rule("bad_rule", "sh", "Chain", "Use &&", "Runs", confirmed=False, counterexample="ParserError 1")
            r_dem = swm.upsert_rule("bad_rule", "sh", "Chain", "Use &&", "Runs", confirmed=False, counterexample="ParserError 2")
            self.assertEqual(r_dem["status"], "demoted")
            swm.upsert_rule("bad_rule", "sh", "Chain", "Use &&", "Runs", confirmed=False, counterexample="ParserError 3")
            r_cap = swm.upsert_rule("bad_rule", "sh", "Chain", "Use &&", "Runs", confirmed=False, counterexample="ParserError 4")
            self.assertEqual(len(r_cap["counterexamples"]), 3)
            md = swm.compile_markdown()
            self.assertIn("custom_io", md)
            self.assertNotIn("bad_rule", md)

    def test_swm_trajectory_compilation_and_generalized_execution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws_cold = Path(td) / "ws_cold"
            ws_warm = Path(td) / "ws_warm"
            ws_cold.mkdir()
            ws_warm.mkdir()
            (ws_cold / "metrics.json").write_text(json.dumps({"tps": 64.2}), encoding="utf-8")
            (ws_warm / "metrics.json").write_text(json.dumps({"tps": 78.5}), encoding="utf-8")
            (ws_warm / "other.json").write_text(json.dumps({"tps": 99.1}), encoding="utf-8")

            swm_dir = Path(td) / "swm"
            swm_cold = SymbolicWorldModel(
                swm_dir, ws_cold, FileTools(ws_cold), ShellTool(ws_cold), DesktopTools(Path(td) / "shots")
            )
            tr = [{"tool_name": "file_read", "args": {"path": "metrics.json"}, "ok": True}]
            compiled = compile_trajectory_skill("read_json_tps", "Read metrics.json and return tps", tr)
            self.assertIsNotNone(compiled)
            out = swm_cold.consolidate_episode("read_json_tps", "Read metrics.json and return tps", True, tr)
            self.assertIsNotNone(out["compiled_skill"])

            # Re-open against ws_warm with fresh values and execute compiled skill in 1 step!
            swm_warm = SymbolicWorldModel(
                swm_dir, ws_warm, FileTools(ws_warm), ShellTool(ws_warm), DesktopTools(Path(td) / "shots")
            )
            r_default = swm_warm.run_skill("read_json_tps")
            self.assertTrue(r_default["ok"])
            self.assertEqual(r_default["last"]["parsed"]["tps"], 78.5)

            r_param = swm_warm.run_skill("read_json_tps", {"path": "other.json"})
            self.assertTrue(r_param["ok"])
            self.assertEqual(r_param["last"]["parsed"]["tps"], 99.1)

    def test_swm_prefix_digest_stability(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            (ws / "config.ini").write_text("[engine]\nctx=1048576\n", encoding="utf-8")
            store = MemoryStore(Path(td) / "mem.sqlite3")
            try:
                swm = SymbolicWorldModel(
                    Path(td) / "swm", ws, FileTools(ws), ShellTool(ws), DesktopTools(Path(td) / "shots")
                )
                engine = LearningEngine(store, Path(td) / "MEMORY_DIGEST.md", swm=swm)
                swm.observe_tool_runs([{"tool_name": "file_read", "args": {"path": "config.ini"}, "ok": True}])
                d1 = engine.rebuild_digest()
                d2 = engine.rebuild_digest()
                self.assertEqual(d1, d2)
                self.assertTrue(d1.startswith("# Symbolic World Model"))
                self.assertIn("config.ini", d1)
            finally:
                store.close()

    def test_swm_starter_blueprints_load_and_execute_skills(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            (ws / "logs").mkdir(parents=True)
            (ws / "metrics.json").write_text(json.dumps({"tps": 55.5, "ok": True}), encoding="utf-8")
            (ws / "config.ini").write_text("[engine]\nctx=1048576\nkv=q4\n", encoding="utf-8")
            (ws / "logs" / "app.log").write_text("INFO boot\nERROR disk timeout code=E77\nWARN retry\n", encoding="utf-8")
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
                blueprints=("windows_dev", "project_lead", "communication_style"),
            )
            st = swm.stats()
            self.assertEqual(st["blueprints_loaded"], 3)
            self.assertGreaterEqual(st["exec_skills_total"], 4)
            self.assertGreaterEqual(st["style_rules"], 4)

            insp = swm.run_skill("inspect_workspace_structure", {"path": "."})
            self.assertTrue(insp["ok"])
            self.assertIn("metrics.json", insp["schemas"])
            self.assertEqual(insp["schemas"]["metrics.json"]["keys"], ["ok", "tps"])

            log_res = swm.run_skill("scan_logs_for_errors", {"path": "logs/app.log"})
            self.assertTrue(log_res["ok"])
            self.assertIn("E77", log_res["codes"])
            self.assertEqual(len(log_res["matches"]), 2)

            cfg_res = swm.run_skill("read_structured_config", {"path": "config.ini"})
            self.assertTrue(cfg_res["ok"])
            self.assertEqual(cfg_res["sections"]["engine"]["kv"], "q4")

    def test_swm_project_playbook_and_mistake_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            swm.update_project("set_goal", project_name="Fastly", goal="50 tok/s at 1M context")
            swm.update_project("upsert_milestone", id="m1", title="1M benchmark", status="in_progress")
            swm.update_project("record_decision", id="d1", decision="Keep RAM L2 at 1 GiB", rationale="Leaves 5 GiB free")

            m1 = swm.log_mistake(
                "cargo_wrong_cwd",
                "Running cargo build from parent dir",
                "Skipped .cargo/config.toml native CPU flags",
                "Manifest-path skips local config",
                "Push-Location engine before cargo build",
                "Verify AVX-512 enabled",
            )
            self.assertEqual(m1["mistake"]["occurrences"], 1)
            self.assertEqual(m1["guard_rule"]["status"], "verified")

            m2 = swm.log_mistake(
                "cargo_wrong_cwd",
                "Running cargo build from parent dir",
                "Repeated build without native flags",
                "Manifest-path skips local config",
                "Push-Location engine before cargo build",
                "Verify AVX-512 enabled",
            )
            self.assertEqual(m2["mistake"]["occurrences"], 2)
            self.assertEqual(m2["guard_rule"]["status"], "core")

            md = swm.compile_markdown()
            self.assertIn("Project Playbook & Mistakes", md)
            self.assertIn("Fastly", md)
            self.assertIn("cargo_wrong_cwd", md)

    def test_swm_communication_style_learning_from_user_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            learned = swm.observe_user_message("Пиши короче, без англицизмов и сразу цифры по замерам.")
            self.assertIn("lang:ru", learned)
            self.assertIn("do:be_concise", learned)
            self.assertIn("do:pure_russian_no_runglish", learned)
            self.assertIn("do:lead_with_metrics", learned)
            self.assertEqual(swm.user_style["language"], "ru")

            swm.learn_style("no_filler_intro", "brevity", "Skip filler greetings", polarity="dont")
            md = swm.compile_markdown()
            self.assertIn("User Communication Style", md)
            self.assertIn("language: ru", md)
            self.assertIn("DONT no_filler_intro", md)

    def test_swm_self_improve_prunes_demoted_and_hardens_rules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            # Create a skill that always fails and run it twice to demote it.
            swm.save_skill(
                "broken_reader",
                "Reads missing file",
                "def run(ctx):\n    return ctx.read_file('does_not_exist.txt')\n",
            )
            self.assertFalse(swm.run_skill("broken_reader")["ok"])
            self.assertFalse(swm.run_skill("broken_reader")["ok"])

            # Manually seed a recurring mistake whose rule slipped below core.
            swm.project_state["mistakes"]["repeat_err"] = {
                "id": "repeat_err",
                "trigger": "Edit",
                "what_went_wrong": "Bad edit",
                "root_cause": "Skipped read",
                "prevention_rule": "Read first",
                "occurrences": 3,
                "updated_ts": 0.0,
            }
            swm.rules["mistake_repeat_err"] = {
                "id": "mistake_repeat_err",
                "domain": "project_mistake",
                "precondition": "Edit",
                "action": "Read first",
                "postcondition": "Clean edit",
                "status": "verified",
                "confirmations": 1,
                "refutations": 0,
                "counterexamples": [],
                "updated_ts": 0.0,
            }
            res = swm.self_improve()
            self.assertTrue(res["ok"])
            self.assertEqual(res["promoted_mistake_rules"], 1)
            self.assertEqual(swm.rules["mistake_repeat_err"]["status"], "core")
            md = swm.compile_markdown()
            self.assertNotIn("broken_reader", md)

    def test_swm_llm_assisted_evolution_with_fake_client(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            (ws / "metrics.json").write_text(json.dumps({"tps": 61.0}), encoding="utf-8")
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            patch = {
                "rules": [{
                    "rule_id": "check_json_keys",
                    "domain": "data",
                    "precondition": "Reading JSON metrics",
                    "action": "Use ctx.parse_json",
                    "postcondition": "Structured dict returned",
                }],
                "mistakes": [{
                    "mistake_id": "bad_flag",
                    "trigger": "Passing unknown flag",
                    "what_went_wrong": "CLI exited 2",
                    "root_cause": "Unchecked help",
                    "prevention_rule": "Verify flags before running",
                }],
                "style": [{
                    "rule_id": "show_tables",
                    "category": "format",
                    "rule": "Use compact before/after tables for benchmarks",
                    "polarity": "do",
                }],
                "skills": [
                    {
                        "name": "safe_metrics_check",
                        "description": "Read metrics.json safely",
                        "code": "def run(ctx, path='metrics.json'):\n    return ctx.parse_json(path)\n",
                    },
                    {
                        "name": "unsafe_os_skill",
                        "description": "Must be rejected",
                        "code": "import os\ndef run(ctx):\n    return {'ok': True}\n",
                    },
                ],
            }
            fake = FakeClient([LlmResponse(text=json.dumps(patch))])
            res = swm.evolve_with_llm(
                fake,
                [{"task_id": "t1", "goal": "bench", "success": False, "steps": 2, "summary": "flag err"}],
                user_feedback="пиши короче",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["applied"]["rules"], 1)
            self.assertEqual(res["applied"]["mistakes"], 1)
            self.assertEqual(res["applied"]["style"], 1)
            self.assertEqual(res["applied"]["skills"], 1)
            self.assertEqual(res["applied"]["skills_rejected"], 1)
            self.assertTrue(swm.run_skill("safe_metrics_check")["ok"])
            self.assertFalse(swm.run_skill("unsafe_os_skill")["ok"])

    def test_desktop_perception_and_input_safety_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dt = DesktopTools(Path(td) / "shots", allow_input=False)
            sz = dt.screen_size()
            self.assertTrue(sz["ok"])
            self.assertGreater(sz["width"], 0)
            self.assertGreater(sz["height"], 0)

            wins = dt.list_windows()
            self.assertTrue(wins["ok"])
            self.assertIsInstance(wins["windows"], list)

            fg = dt.active_window()
            self.assertTrue(fg["ok"])
            self.assertIn("bounds", fg)

            self.assertEqual(dt.parse_hotkey("ctrl+shift+s"), [0x11, 0x10, ord("S")])
            self.assertEqual(dt.parse_hotkey("alt+tab"), [0x12, 0x09])

            for res in (
                dt.click(10, 10),
                dt.type_text("hello"),
                dt.hotkey("ctrl+c"),
                dt.focus_window("Notepad"),
                dt.launch_app("notepad.exe"),
            ):
                self.assertFalse(res["ok"])
                self.assertIn("disabled", res["error"].lower())

            dt_on = DesktopTools(Path(td) / "shots", allow_input=True)
            blocked = dt_on.launch_app("diskpart")
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked.get("blocked"))

    def test_swm_pc_control_blueprint_and_snapshot_skill(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()

            class StubDesktop:
                def screen_size(self):
                    return {"ok": True, "width": 1920, "height": 1080}

                def active_window(self):
                    return {"ok": True, "hwnd": 101, "title": "Notepad", "bounds": [0, 0, 800, 600]}

                def list_windows(self):
                    return {"ok": True, "windows": [{"hwnd": 101, "title": "Notepad", "is_foreground": True}]}

                def uia_inspect(self, window_title="", max_items=60):
                    return {
                        "ok": True,
                        "window_title": window_title or "Notepad",
                        "elements": [
                            {"name": "File", "control_type": "MenuItem", "automation_id": "file_menu", "rel_pos": [0.05, 0.04], "enabled": True},
                            {"name": "Text Editor", "control_type": "Document", "automation_id": "editor", "rel_pos": [0.5, 0.5], "enabled": True},
                        ],
                    }

            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                StubDesktop(),  # type: ignore[arg-type]
                blueprints=("pc_control",),
            )
            st = swm.stats()
            self.assertEqual(st["blueprints_loaded"], 1)
            self.assertGreaterEqual(st["exec_skills_total"], 3)
            snap = swm.run_skill("pc_snapshot_desktop")
            self.assertTrue(snap["ok"])
            self.assertEqual(snap["active_window"]["title"], "Notepad")
            self.assertEqual(len(snap["controls"]), 2)

    def test_swm_app_ui_affordance_map_compression(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            updated = swm.observe_tool_runs([
                {"tool_name": "desktop_active_window", "args": {}, "ok": True, "payload": {"ok": True, "title": "Notepad"}},
                {
                    "tool_name": "desktop_uia_inspect",
                    "args": {"window_title": "Notepad"},
                    "ok": True,
                    "payload": {
                        "ok": True,
                        "window_title": "Notepad",
                        "elements": [
                            {"name": "Save", "control_type": "Button", "automation_id": "btn_save", "rel_pos": [0.1, 0.05]},
                            {"name": "Editor", "control_type": "Edit", "automation_id": "txt_main", "rel_pos": [0.5, 0.5]},
                        ],
                    },
                },
                {
                    "tool_name": "desktop_click_control",
                    "args": {"window_title": "Notepad", "query": "Save"},
                    "ok": True,
                    "payload": {"ok": True, "window_title": "Notepad"},
                },
                {
                    "tool_name": "desktop_hotkey",
                    "args": {"keys": "ctrl+s"},
                    "ok": True,
                    "payload": {"ok": True, "keys": "ctrl+s"},
                },
            ])
            self.assertEqual(updated, 4)
            app = swm.env_map["apps"]["notepad"]
            self.assertEqual(app["controls"][0]["rel_pos"], [0.1, 0.05])
            self.assertIn("click_control:Save", app["verified_actions"])
            self.assertIn("hotkey:ctrl+s", app["verified_actions"])
            self.assertEqual(swm.stats()["env_apps"], 1)
            md = swm.compile_markdown()
            self.assertIn("app 'Notepad'", md)
            self.assertIn("hotkey:ctrl+s", md)

    def test_swm_compile_and_replay_pc_gui_macro(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            events: list[tuple[str, Any]] = []

            class FakeDesktop:
                def focus_window(self, title_query: str):
                    events.append(("focus", title_query))
                    return {"ok": True, "title": title_query}

                def click_control(self, window_title: str, query: str, button: str = "left", clicks: int = 1):
                    events.append(("click_control", (window_title, query, button, clicks)))
                    return {"ok": True, "window_title": window_title}

                def type_text(self, text: str, interval_ms: int = 0):
                    events.append(("type", text))
                    return {"ok": True, "typed_chars": len(text)}

                def hotkey(self, keys: str):
                    events.append(("hotkey", keys))
                    return {"ok": True, "keys": keys}

            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                FakeDesktop(),  # type: ignore[arg-type]
            )
            tr = [
                {"tool_name": "desktop_focus_window", "args": {"title_query": "Notepad"}, "ok": True},
                {"tool_name": "desktop_click_control", "args": {"window_title": "Notepad", "query": "Editor"}, "ok": True},
                {"tool_name": "desktop_type", "args": {"text": "Привет мир"}, "ok": True},
                {"tool_name": "desktop_hotkey", "args": {"keys": "ctrl+s"}, "ok": True},
            ]
            out = swm.consolidate_episode("save_note_macro", "Focus Notepad, click Editor, type text, save", True, tr)
            self.assertIsNotNone(out["compiled_skill"])

            # Replay compiled 1-step PC macro with DIFFERENT window title and text!
            res = swm.run_skill("save_note_macro", {"window_title": "VS Code", "text": "Новые данные 2026"})
            self.assertTrue(res["ok"])
            self.assertEqual(events[0], ("focus", "VS Code"))
            self.assertEqual(events[1][0], "click_control")
            self.assertEqual(events[2], ("type", "Новые данные 2026"))
            self.assertEqual(events[3], ("hotkey", "ctrl+s"))

    def test_runner_dispatches_pc_and_swm_tools_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            fake = FakeClient([
                LlmResponse(text="", tool_calls=[ToolCall("1", "desktop_active_window", {})]),
                LlmResponse(text="", tool_calls=[ToolCall("2", "swm_load_blueprint", {"name": "pc_control"})]),
                LlmResponse(text="", tool_calls=[ToolCall("3", "swm_inspect", {"section": "env"})]),
                LlmResponse(text="FINAL: PC_READY", tool_calls=[]),
            ])
            runner = AgentRunner(ws, Path(td) / "state", fake)  # type: ignore[arg-type]
            try:
                res = runner.run_task("Inspect active window and enable pc_control SWM", task_id="pc_init")
                self.assertTrue(res.success)
                self.assertEqual(res.steps, 4)
                self.assertEqual(res.answer, "PC_READY")
                self.assertEqual(runner.swm.stats()["blueprints_loaded"], 1)
                self.assertGreaterEqual(runner.swm.stats()["exec_skills_total"], 3)
            finally:
                runner.close()

    def test_swm_precondition_guard_and_recovery_hints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
                blueprints=("windows_dev", "pc_control"),
            )
            self.assertIsNotNone(swm.check_preconditions("shell_run", {"command": "dir && echo ok"}))
            self.assertIsNone(swm.check_preconditions("shell_run", {"command": "Write-Output 'a && b'"}))
            self.assertIsNone(swm.check_preconditions("shell_run", {"command": "dir; echo ok"}))
            self.assertIsNotNone(swm.check_preconditions("desktop_click", {"x": -5, "y": 20}))
            self.assertIsNotNone(swm.check_preconditions("desktop_uia_action", {"action": "explode"}))
            self.assertIsNone(swm.check_preconditions("desktop_uia_action", {"action": "invoke"}))

            swm.log_mistake(
                "approval_required",
                "Running desktop_uia_action for large order",
                "ERROR: Approval required for Amount > 100",
                "chkApprove unchecked",
                "Toggle chkApprove before invoking btnSubmitOrder",
            )
            hint = swm.recovery_hint_for_error("desktop_uia_action", "ERROR: Approval required for Amount > 100")
            self.assertIsNotNone(hint)
            self.assertIn("chkApprove", hint or "")

    def test_swm_ui_state_transition_graph_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            swm.observe_tool_runs([
                {
                    "tool_name": "desktop_uia_inspect",
                    "args": {"window_title": "FastlyDesk"},
                    "ok": True,
                    "payload": {
                        "ok": True,
                        "window_title": "FastlyDesk",
                        "elements": [
                            {"name": "Orders", "automation_id": "tabOrders", "control_type": "TabItem", "selected": True, "rel_pos": [0.1, 0.05], "patterns": ["SelectionItem"]},
                        ],
                    },
                },
                {
                    "tool_name": "desktop_uia_action",
                    "args": {"window_title": "FastlyDesk", "query": "Settings", "action": "select"},
                    "ok": True,
                    "payload": {
                        "ok": True,
                        "window_title": "FastlyDesk",
                        "control": {"name": "Settings", "selected": True},
                    },
                },
                {
                    "tool_name": "desktop_uia_inspect",
                    "args": {"window_title": "FastlyDesk"},
                    "ok": True,
                    "payload": {
                        "ok": True,
                        "window_title": "FastlyDesk",
                        "elements": [
                            {"name": "Settings", "automation_id": "tabSettings", "control_type": "TabItem", "selected": True, "rel_pos": [0.2, 0.05], "patterns": ["SelectionItem"]},
                            {"name": "Tax Rate", "automation_id": "txtTaxRate", "control_type": "Edit", "value": "", "rel_pos": [0.4, 0.2], "patterns": ["Value"]},
                        ],
                    },
                },
            ])
            self.assertGreaterEqual(swm.stats()["env_transitions"], 2)
            md = swm.compile_markdown()
            self.assertIn("transition [FastlyDesk]", md)
            self.assertIn("txtTaxRate", md)

    def test_swm_llm_skill_synthesis_and_self_repair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            synth_resp = json.dumps({
                "name": "smart_order_submit",
                "description": "Fill order fields and submit conditionally",
                "params_schema": {"window_title": {"type": "str"}, "order_id": {"type": "str"}},
                "code": "def run(ctx, window_title='', order_id=''):\n    return {'ok': True, 'order_id': order_id}\n",
            })
            repair_resp = json.dumps({
                "code": "def run(ctx, window_title='', order_id=''):\n    return {'ok': True, 'repaired': True, 'order_id': order_id}\n",
                "fix_summary": "Returned repaired flag",
            })
            unsafe_repair = json.dumps({
                "code": "import os\ndef run(ctx):\n    return {'ok': True}\n",
                "fix_summary": "bad",
            })
            fake = FakeClient([
                LlmResponse(text=synth_resp),
                LlmResponse(text=repair_resp),
                LlmResponse(text=unsafe_repair),
            ])
            saved = swm.synthesize_skill_with_llm(
                fake,
                "submit_order",
                "Submit order with approval",
                [
                    {"tool_name": "desktop_uia_action", "args": {"query": "txtOrderId"}, "ok": True},
                    {"tool_name": "desktop_uia_action", "args": {"query": "btnSubmitOrder"}, "ok": True},
                ],
            )
            self.assertIsNotNone(saved)
            self.assertTrue(swm.run_skill("smart_order_submit", {"order_id": "X1"})["ok"])

            rep = swm.repair_skill_with_llm(fake, "smart_order_submit", {"order_id": "X1"}, "Missing flag")
            self.assertTrue(rep["ok"])
            self.assertTrue(swm.run_skill("smart_order_submit", {"order_id": "X1"}).get("repaired"))

            bad_rep = swm.repair_skill_with_llm(fake, "smart_order_submit", {}, "Try unsafe")
            self.assertFalse(bad_rep["ok"])

    def test_real_windows_winforms_uia_semantic_control_end_to_end(self) -> None:
        from eval_pc_control import FastlyDeskProcess

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "desk"
            out_dir.mkdir()
            dt = DesktopTools(out_dir / "shots", allow_input=True)
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                out_dir,
                FileTools(out_dir),
                ShellTool(out_dir),
                dt,
            )
            try:
                with FastlyDeskProcess(out_dir) as app:
                    insp = dt.uia_inspect(app.title, max_items=40)
                    self.assertTrue(insp["ok"], insp)
                    self.assertGreaterEqual(len(insp["elements"]), 5)

                    r_id = dt.uia_action(app.title, "txtOrderId", action="set_value", value="ORD-LIVE1")
                    r_amt = dt.uia_action(app.title, "txtAmount", action="set_value", value="250")
                    r_fail = dt.uia_action(app.title, "btnSubmitOrder", action="invoke")
                    r_stat1 = dt.uia_action(app.title, "txtOrderStatus", action="read")
                    self.assertTrue(all(x["ok"] for x in (r_id, r_amt, r_fail, r_stat1)))
                    self.assertIn("Approval required", str((r_stat1.get("control") or {}).get("value", "")))

                    r_chk = dt.uia_action(app.title, "chkApprove", action="toggle")
                    r_ok = dt.uia_action(app.title, "btnSubmitOrder", action="invoke")
                    r_stat2 = dt.uia_action(app.title, "txtOrderStatus", action="read")
                    self.assertTrue(all(x["ok"] for x in (r_chk, r_ok, r_stat2)))
                    self.assertEqual((r_chk.get("control") or {}).get("toggle_state"), "On")
                    self.assertIn("APPROVED:ORD-LIVE1:250", str((r_stat2.get("control") or {}).get("value", "")))

                    order_json = json.loads((out_dir / "order_result.json").read_text(encoding="utf-8-sig"))
                    self.assertEqual(order_json["order_id"], "ORD-LIVE1")
                    self.assertTrue(order_json["approved"])

                    swm.observe_tool_runs([
                        {"tool_name": "desktop_uia_inspect", "args": {"window_title": app.title}, "ok": True, "payload": insp},
                        {"tool_name": "desktop_uia_action", "args": {"window_title": app.title, "query": "chkApprove", "action": "toggle"}, "ok": True, "payload": r_chk},
                    ])
                    self.assertGreaterEqual(swm.stats()["env_apps"], 1)
                    self.assertGreaterEqual(swm.stats()["env_transitions"], 1)
            finally:
                dt.close()

    def test_eval_pc_control_task_definitions_cold_vs_warm_distinct(self) -> None:
        from eval_pc_control import build_gui_tasks

        with tempfile.TemporaryDirectory() as td:
            c_tasks = build_gui_tasks("FastlyDesk ERP [C]", Path(td) / "c", variant="cold")
            w_tasks = build_gui_tasks("FastlyDesk ERP [W]", Path(td) / "w", variant="warm")
            self.assertEqual(len(c_tasks), 6)
            self.assertEqual(len(w_tasks), 6)
            for ct, wt in zip(c_tasks, w_tasks):
                self.assertEqual(ct["id"], wt["id"])
                self.assertNotEqual(ct["meta"], wt["meta"])

    def test_parse_qwen_xml_tool_calls_and_nested_json_params(self) -> None:
        raw = (
            "Calling tools.\n"
            "<tool_call>\n<function=file_read>\n<parameter=path>\nmetrics.json\n</parameter>\n</function>\n</tool_call>\n"
            "<tool_call>\n<function=dir_list>\n</function>\n</tool_call>\n"
            "<tool_call>\n<function=swm_run_skill>\n<parameter=name>\nread_json_tps\n</parameter>\n"
            '<parameter=params>\n{"path": "other.json"}\n</parameter>\n'
            "<parameter=dry_run>\ntrue\n</parameter>\n</function>\n</tool_call>"
        )
        cleaned, calls = parse_tool_calls_from_text(raw)
        self.assertEqual(cleaned, "Calling tools.")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].name, "file_read")
        self.assertEqual(calls[0].arguments, {"path": "metrics.json"})
        self.assertEqual(calls[1].name, "dir_list")
        self.assertEqual(calls[1].arguments, {})
        self.assertEqual(calls[2].name, "swm_run_skill")
        self.assertEqual(calls[2].arguments["name"], "read_json_tps")
        self.assertEqual(calls[2].arguments["params"], {"path": "other.json"})
        self.assertIs(calls[2].arguments["dry_run"], True)

        # JSON fallback remains intact.
        _, jcalls = parse_tool_calls_from_text('<tool_call>{"name": "dir_list", "arguments": {"path": "."}}</tool_call>')
        self.assertEqual(len(jcalls), 1)
        self.assertEqual(jcalls[0].name, "dir_list")
        self.assertEqual(jcalls[0].arguments, {"path": "."})

    def test_swm_compiled_uia_skill_has_clean_semantic_params(self) -> None:
        from fastly_agent.swm.skill_runtime import compile_trajectory_skill

        tr = [
            {
                "tool_name": "desktop_uia_action",
                "args": {"window_title": "FastlyDesk [C]", "query": "txtOrderId", "action": "SetValue", "value": "ORD-1"},
                "ok": True,
                "payload": {"ok": True},
            },
            {
                "tool_name": "desktop_uia_action",
                "args": {"window_title": "FastlyDesk [C]", "query": "txtAmount", "action": "set_value", "value": "250"},
                "ok": True,
                "payload": {"ok": True},
            },
            {
                "tool_name": "desktop_uia_action",
                "args": {"window_title": "FastlyDesk [C]", "query": "chkApprove", "action": "toggle"},
                "ok": True,
                "payload": {"ok": True, "control": {"toggle_state": "On"}},
            },
            {
                "tool_name": "desktop_uia_action",
                "args": {"window_title": "FastlyDesk [C]", "query": "btnSubmitOrder", "action": "invoke"},
                "ok": True,
                "payload": {"ok": True},
            },
            {
                "tool_name": "desktop_uia_action",
                "args": {"window_title": "FastlyDesk [C]", "query": "txtOrderStatus", "action": "read"},
                "ok": True,
                "payload": {"ok": True},
            },
        ]
        compiled = compile_trajectory_skill("gui_order", "Submit order", tr)
        self.assertIsNotNone(compiled)
        assert compiled is not None
        schema = compiled["params_schema"]
        self.assertEqual(set(schema.keys()), {"window_title", "txtOrderId", "txtAmount"})
        self.assertIn("value='on'", compiled["code"])
        self.assertIn("action='set_value'", compiled["code"])
        self.assertIn("action='invoke'", compiled["code"])
        self.assertNotIn("step2_window_title", compiled["code"])
        self.assertNotIn("step3_query", compiled["code"])

    def test_uia_action_aliases_and_compact_obs_preview(self) -> None:
        from fastly_agent.runner import BASE_SYSTEM_PROMPT, _format_obs_preview
        from fastly_agent.tools.desktop import normalize_uia_action

        self.assertEqual(normalize_uia_action("SetValue"), "set_value")
        self.assertEqual(normalize_uia_action("set"), "set_value")
        self.assertEqual(normalize_uia_action("click"), "invoke")
        self.assertEqual(normalize_uia_action("press"), "invoke")
        self.assertEqual(normalize_uia_action("check"), "toggle")
        self.assertEqual(normalize_uia_action("Select"), "select")
        self.assertEqual(normalize_uia_action("get_value"), "read")
        self.assertEqual(normalize_uia_action("explode"), "explode")

        from fastly_agent.llm import ToolCall, format_tool_calls_compact, parse_tool_calls_from_text
        from fastly_agent.runner import build_system_prompt

        self.assertNotIn("<function=TOOL_NAME>", BASE_SYSTEM_PROMPT)
        self.assertIn('<call>{"t":"file_read"', BASE_SYSTEM_PROMPT)
        self.assertIn("<function=file_read>", build_system_prompt(compact_calls=False))
        # Compact tool-call round-trip + malformed block preservation
        c_str = format_tool_calls_compact([
            ToolCall("0", "desktop_uia_action", {"window_title": "App", "query": "btnSave", "action": "invoke"}),
            ToolCall("1", "file_read", {"path": "README.md"}),
        ])
        cleaned, parsed = parse_tool_calls_from_text("note\n" + c_str + "\n<call>{broken}</call>")
        self.assertEqual([c.name for c in parsed], ["desktop_uia_action", "file_read"])
        self.assertEqual(parsed[0].arguments["query"], "btnSave")
        self.assertIn("<call>{broken}</call>", cleaned)
        # Bare compact JSON tool line recovery (when model omits <call> wrapper inside ```json fence)
        _, b_calls = parse_tool_calls_from_text('```json\n{"t":"file_write","a":{"path":"a.py","content":"x=1"}}\n```')
        self.assertEqual(len(b_calls), 1)
        self.assertEqual(b_calls[0].name, "file_write")
        # Unclosed consecutive <call> blocks (mw_05 regression) + truncated tail preservation
        unclosed = (
            '<call>{"t":"file_write","a":{"path":"t.py","content":"x=1\\n"}}\n'
            '<call>{"t":"file_write","a":{"path":"r.ps1","content":"echo ok"}}\n'
            '<call>{"t":"shell_run","a":{"command":"cut'
        )
        u_clean, u_calls = parse_tool_calls_from_text(unclosed)
        self.assertEqual([c.name for c in u_calls], ["file_write", "file_write"])
        self.assertEqual(u_calls[0].arguments["path"], "t.py")
        self.assertEqual(u_calls[1].arguments["path"], "r.ps1")
        self.assertIn('<call>{"t":"shell_run"', u_clean)

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
            )
            self.assertIsNone(swm.check_preconditions("desktop_uia_action", {"action": "SetValue"}))
            self.assertIsNone(swm.check_preconditions("desktop_uia_action", {"action": "Select"}))
            before_rules = set(swm.rules.keys())
            swm.extract_rules_from_episode(
                False,
                [{"tool_name": "TOOL_NAME", "ok": False, "result_preview": '{"error": "Unknown tool: TOOL_NAME"}'}],
            )
            self.assertEqual(set(swm.rules.keys()), before_rules)

        payload = {
            "ok": True,
            "window_title": "FastlyDesk ERP [X]",
            "elements": [
                {"name": "", "automation_id": "", "control_type": "Pane", "patterns": [], "rect": [0, 0, 100, 100]},
                {"name": "Orders", "automation_id": "tabOrders", "control_type": "TabItem", "patterns": ["SelectionItem"], "selected": True, "rect": [1, 2, 3, 4]},
                {"name": "Settings", "automation_id": "tabSettings", "control_type": "TabItem", "patterns": ["SelectionItem"], "selected": False, "rect": [1, 2, 3, 4]},
                {"name": "Export", "automation_id": "tabExport", "control_type": "TabItem", "patterns": ["SelectionItem"], "selected": False, "rect": [1, 2, 3, 4]},
            ],
        }
        prev = _format_obs_preview("desktop_uia_inspect", payload)
        self.assertIn("Orders", prev)
        self.assertIn("Settings", prev)
        self.assertIn("Export", prev)
        self.assertNotIn("Pane", prev)
        self.assertNotIn("rect", prev)
        self.assertLessEqual(len(prev), 3000)

    def test_swm_skills_never_truncated_and_rule_slug_idempotent(self) -> None:
        from fastly_agent.runner import _format_obs_preview
        from fastly_agent.swm.world_model import _rule_slug
        from fastly_agent.tools.desktop import _clean_control_query

        slug = _rule_slug("mistake_gui_end_to_end_order_and_export_desktop_uia_action")
        self.assertFalse(slug.endswith("_"), slug)
        self.assertEqual(_clean_control_query("id=tabOrders"), "tabOrders")
        self.assertEqual(_clean_control_query("name='Orders'"), "Orders")
        self.assertEqual(_clean_control_query("automation_id=\"txtAmount\""), "txtAmount")

        preview = _format_obs_preview(
            "desktop_uia_inspect",
            {
                "ok": True,
                "window_title": "FastlyDesk ERP [Z]",
                "elements": [
                    {"name": "Orders", "automation_id": "tabOrders", "control_type": "TabItem", "patterns": ["SelectionItem"], "selected": True},
                ],
            },
        )
        self.assertIn("tabOrders", preview)
        self.assertIn("Orders", preview)
        self.assertNotIn("id=", preview)
        self.assertNotIn("name=", preview)

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            swm = SymbolicWorldModel(
                Path(td) / "swm",
                ws,
                FileTools(ws),
                ShellTool(ws),
                DesktopTools(Path(td) / "shots"),
                blueprints=("pc_control", "windows_dev"),
            )
            # Trigger trailing-underscore truncation boundary twice -> must promote cleanly without KeyError.
            r1 = swm.log_mistake(
                "gui_end_to_end_order_and_export_desktop_uia_action",
                "Running desktop_uia_action",
                "control not found",
                "stale prefix",
                "Use bare automation id",
            )
            r2 = swm.log_mistake(
                "gui_end_to_end_order_and_export_desktop_uia_action",
                "Running desktop_uia_action",
                "control not found",
                "stale prefix",
                "Use bare automation id",
            )
            self.assertTrue(r1["ok"] and r2["ok"])
            self.assertEqual(r2["guard_rule"]["status"], "core")

            # Add lots of rules/apps/mistakes and verify Executable Skills stay at the top and un-truncated.
            for i in range(25):
                swm.upsert_rule(
                    f"extra_rule_{i}",
                    "stress",
                    "Some very long precondition description " * 3,
                    "Perform careful verified action " * 3,
                    "Expected clean postcondition " * 3,
                    confirmed=True,
                )
            for i in range(8):
                swm.log_mistake(
                    f"stress_mistake_{i}",
                    "Trigger " + "x" * 60,
                    "Wrong " + "y" * 80,
                    "Cause " + "z" * 60,
                    "Fix " + "w" * 80,
                )
            swm.save_skill(
                "gui_order_fast",
                "Submit order in 1 step",
                "def run(ctx, window_title='', txtOrderId=''):\n    return {'ok': True}\n",
                params_schema={"window_title": {"type": "str"}, "txtOrderId": {"type": "str"}},
                verified=True,
            )
            md = swm.compile_markdown()
            idx_skills = md.find("## Executable Skills")
            idx_rules = md.find("## Causal Rules & Invariants")
            self.assertGreater(idx_skills, 0)
            self.assertGreater(idx_rules, idx_skills)
            self.assertIn("gui_order_fast", md)

    def test_swm_run_skill_compact_preview_and_zero_tool_guard(self) -> None:
        from fastly_agent.runner import _format_obs_preview
        from fastly_agent.swm.skill_runtime import compile_trajectory_skill

        huge_elements = [
            {"name": f"Control {i}", "automation_id": f"ctrl_{i}", "control_type": "Text", "patterns": []}
            for i in range(60)
        ]
        preview = _format_obs_preview(
            "swm_run_skill",
            {
                "ok": True,
                "skill": "gui_export_report",
                "steps": [
                    {"ok": True, "window_title": "FastlyDesk ERP [W]", "elements": huge_elements},
                    {"ok": True, "action": "select", "control": {"automation_id": "tabExport", "selected": True}},
                    {"ok": True, "action": "read", "control": {"automation_id": "txtExportStatus", "value": "EXPORTED:Q1-BETA"}},
                ],
            },
        )
        self.assertIn("skill=gui_export_report ok=True steps=3", preview)
        self.assertIn("controls=60", preview)
        self.assertIn("EXPORTED:Q1-BETA", preview)
        self.assertNotIn("ctrl_50", preview)
        self.assertLessEqual(len(preview), 2400)

        # Intermediate desktop_uia_inspect dropped when desktop_uia_action follows.
        sk_mut = compile_trajectory_skill(
            "gui_mut",
            "Fill and submit",
            [
                {"tool_name": "desktop_uia_inspect", "args": {"window_title": "App"}, "ok": True},
                {"tool_name": "desktop_uia_action", "args": {"window_title": "App", "query": "txtOrderId", "action": "set_value", "value": "1"}, "ok": True},
                {"tool_name": "desktop_uia_inspect", "args": {"window_title": "App"}, "ok": True},
                {"tool_name": "desktop_uia_action", "args": {"window_title": "App", "query": "btnSubmit", "action": "invoke"}, "ok": True},
            ],
        )
        assert sk_mut is not None
        self.assertNotIn("ctx.uia_inspect", sk_mut["code"])

        # Inspect-only task keeps ctx.uia_inspect.
        sk_insp = compile_trajectory_skill(
            "gui_map_tabs",
            "Inspect tabs",
            [{"tool_name": "desktop_uia_inspect", "args": {"window_title": "App"}, "ok": True}],
        )
        assert sk_insp is not None
        self.assertIn("ctx.uia_inspect", sk_insp["code"])

        # Zero-tool hallucination guard nudges once on step 1 for action tasks with use_memory=True.
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            (ws / "cfg.txt").write_text("live-ok", encoding="utf-8")
            fake = FakeClient([
                LlmResponse(text="FINAL: already done", tool_calls=[]),
                LlmResponse(text="", tool_calls=[ToolCall("1", "file_read", {"path": "cfg.txt"})]),
                LlmResponse(text="FINAL: live-ok", tool_calls=[]),
            ])
            runner = AgentRunner(ws, Path(td) / "state", fake)  # type: ignore[arg-type]
            try:
                res = runner.run_task(
                    "Read file cfg.txt and reply FINAL: <content>",
                    task_id="guard_test",
                    verifier=lambda ans, _tr: "live-ok" in ans,
                    use_memory=True,
                )
                self.assertTrue(res.success)
                self.assertEqual(res.steps, 3)
                self.assertEqual(res.answer, "live-ok")
            finally:
                runner.close()

    def test_swm_compiled_skill_description_is_generalized(self) -> None:
        from fastly_agent.swm.skill_runtime import compile_trajectory_skill

        tr = [
            {
                "tool_name": "desktop_uia_action",
                "args": {"window_title": "FastlyDesk ERP [97D21D]", "query": "txtOrderId", "action": "set_value", "value": "ORD-C101"},
                "ok": True,
                "payload": {"ok": True},
            },
            {
                "tool_name": "desktop_uia_action",
                "args": {"window_title": "FastlyDesk ERP [97D21D]", "query": "txtAmount", "action": "set_value", "value": "45"},
                "ok": True,
                "payload": {"ok": True},
            },
        ]
        compiled = compile_trajectory_skill(
            "gui_submit_small_order",
            "In window 'FastlyDesk ERP [97D21D]', submit order 'ORD-C101' with amount '45'.",
            tr,
        )
        assert compiled is not None
        desc = compiled["description"]
        self.assertTrue(desc.startswith("[1-step skill]"), desc)
        self.assertIn("<window_title>", desc)
        self.assertIn("<txtOrderId>", desc)
        self.assertIn("<txtAmount>", desc)
        self.assertNotIn("97D21D", desc)
        self.assertNotIn("ORD-C101", desc)

    def test_runner_auto_repairs_failing_swm_skill(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            (ws / "data.txt").write_text("FIXED-42", encoding="utf-8")
            repair_json = json.dumps({
                "code": "def run(ctx, path='data.txt'):\n    return ctx.read_file(path)\n",
                "fix_summary": "Read data.txt instead of missing.txt",
            })
            fake = FakeClient([
                LlmResponse(text="", tool_calls=[ToolCall("1", "swm_run_skill", {"name": "flaky_reader", "params": {"path": "data.txt"}})]),
                LlmResponse(text=repair_json, tool_calls=[]),
                LlmResponse(text="FINAL: FIXED-42", tool_calls=[]),
            ])
            runner = AgentRunner(ws, Path(td) / "state", fake)  # type: ignore[arg-type]
            try:
                runner.swm.save_skill(
                    "flaky_reader",
                    "Reads target file",
                    "def run(ctx, path='data.txt'):\n    return ctx.read_file('missing.txt')\n",
                    params_schema={"path": {"type": "str", "default": "data.txt"}},
                    verified=True,
                )
                res = runner.run_task(
                    "Read file data.txt using flaky_reader and reply FINAL: <content>",
                    task_id="repair_live",
                    verifier=lambda ans, tr: "FIXED-42" in ans and any(r["ok"] and "auto_repaired" in r["result_preview"] for r in tr),
                )
                self.assertTrue(res.success, f"answer={res.answer!r} runs={res.tool_runs}")
                self.assertEqual(res.swm_skill_hits, 1)
                self.assertEqual(res.steps, 2)
            finally:
                runner.close()


if __name__ == "__main__":
    unittest.main()
