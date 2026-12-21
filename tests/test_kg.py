import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpas_kg import build_graph, extract, read_chunks
from gpas_kg.graph import KNOWLEDGE_LAYERS

ROOT = Path(__file__).resolve().parents[1]


def record():
    """Single-edge fixture for the controlled Chinese grammar."""
    return extract(
        {
            "article_id": "review",
            "chunk_id": "review:chunk:0001",
            "chunk_directory_type": "前言",
            "chunk_text": "儿童血流感染综述纳入了17项研究。",
        }
    )


class GraphTests(unittest.TestCase):
    def test_published_excerpts_preserve_source_ids_and_literal_mentions(self):
        rows = [
            extract(chunk)
            for path in sorted((ROOT / "examples").glob("*.md"))
            for chunk in read_chunks(path)
        ]
        graph = build_graph(rows)
        passages = {c["chunk_id"]: c["text"] for c in graph["chunks"]}
        self.assertEqual(
            set(passages),
            {
                "10.1186_s13756-018-0422-1:chunk:0002",
                "10.1186_s13756-019-0667-3:chunk:0001",
                "10.1186_s13756-019-0673-5:chunk:0001",
            },
        )
        for text in passages.values():
            self.assertIn("\n\nMethods: ", text)
            self.assertIn("\n\nResults: ", text)
            self.assertNotIn("doi.org", text)
        self.assertEqual(len(graph["entities"]), 19)
        self.assertEqual(len(graph["edges"]), 20)
        for edge in graph["edges"]:
            self.assertEqual(edge["predicate"], "MENTIONS")
            self.assertEqual(edge["subject"], edge["article_id"])
            self.assertIn(edge["object"].casefold(), passages[edge["chunk_id"]].casefold())
        self.assertEqual(
            {e["article_id"] for e in graph["edges"] if e["object"] == "Escherichia coli"},
            {"10.1186_s13756-018-0422-1", "10.1186_s13756-019-0673-5"},
        )
        for rel in graph["relations"]:
            self.assertEqual(len(rel["support_chunks"]), 1)
            self.assertEqual(len(rel["evidence"]), 2)
            self.assertFalse(rel["is_extension"])

    def test_numbered_and_line_based_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "study.md"
            path.write_text(
                "## 前言 [chunk:0007]\nsepsis\n\nSepsis\n"
                "## 实验方法和结果分析\n调查记录了感染率。\n调查记录了病例数。\n",
                encoding="utf-8",
            )
            chunks = list(read_chunks(path))
            self.assertEqual(
                [c["chunk_id"] for c in chunks],
                ["study:chunk:0007", "study:chunk:0001", "study:chunk:0002"],
            )
            self.assertEqual(chunks[0]["chunk_text"], "sepsis\n\nSepsis")
            self.assertEqual(len(extract(chunks[0])["traditional"]["relations"]), 1)
            path.write_text("## 前言 [chunk:0007]\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "empty passage"):
                list(read_chunks(path))

    def test_controlled_clauses_and_auxiliary_separation(self):
        rows = [
            extract(
                {
                    "article_id": "review",
                    "chunk_id": f"review:chunk:{index:04d}",
                    "chunk_directory_type": section,
                    "chunk_text": "感染监测年报收录了尿路感染、血流感染、医院获得性肺炎。",
                }
            )
            for index, section in enumerate(("前言", "实验方法和结果分析", "结论与讨论"))
        ]
        graph = build_graph(rows)
        self.assertEqual(
            {r["layer_name"] for r in graph["auxiliary_layers"]},
            {"claim_layer", "activity_process_layer", "star_5d_layer"},
        )
        self.assertEqual(len(graph["relations"]), 3)
        self.assertEqual(len(graph["edges"]), 9)
        for edge in graph["edges"]:
            self.assertEqual(edge["subject"], "感染监测年报")
            self.assertEqual(edge["predicate"], "CONTAINS")
        claim = rows[0]["kg_payload"]["layers"]["claim_layer"]["claims"][0]
        self.assertEqual(len(claim["related_entities"]), 4)
        self.assertNotIn("object_entity", claim)

    def test_type_normalization_and_evidence_across_documents(self):
        a = record()
        b = record()
        b.update(article_id="copy", chunk_id="copy:chunk:0001")
        del b["traditional"]
        layer = b["kg_payload"]["layers"]["entity_layer"]
        layer["entities"][0]["type"] = "文献来源"
        layer["triples"][0]["predicate"] = "includes"
        graph = build_graph([a, b])
        self.assertEqual(len(graph["entities"]), 2)
        self.assertEqual(len(graph["relations"]), 1)
        self.assertEqual(len(graph["edges"]), 2)
        self.assertEqual(graph["relations"][0]["support_docs"], ["copy", "review"])
        self.assertFalse(graph["relations"][0]["is_extension"])
        self.assertEqual(graph["relations"][0]["id"], build_graph([b, a])["relations"][0]["id"])

    def test_homonyms_stay_distinct_in_export(self):
        a = record()
        del a["traditional"]
        a["kg_payload"]["layers"]["entity_layer"]["entities"][0]["type"] = "Database"
        b = record()
        b["chunk_id"] = "second"
        graph = build_graph([a, b])
        self.assertEqual(len(graph["entities"]), 3)
        self.assertEqual(len({e["subject"] for e in graph["edges"]}), 2)

    def test_layer_aliases_and_non_english_extensions(self):
        for name in KNOWLEDGE_LAYERS:
            a = record()
            del a["traditional"]
            layers = a["kg_payload"]["layers"]
            layers[name] = layers.pop("entity_layer")
            layers[name]["triples"][0]["predicate"] = "用于比较"
            graph = build_graph([a])
            self.assertEqual(graph["edges"][0]["predicate"], "用于比较")
            self.assertTrue(graph["relations"][0]["is_extension"])

    def test_bad_references_are_not_linked_across_views(self):
        a = record()
        a["kg_payload"]["layers"]["entity_layer"]["entities"].pop()
        with self.assertRaisesRegex(ValueError, "unresolved endpoint"):
            build_graph([a])
        with self.assertRaisesRegex(ValueError, "duplicate chunk"):
            build_graph([record(), record()])
        with self.assertRaisesRegex(ValueError, "no input"):
            build_graph([])
        with self.assertRaisesRegex(ValueError, "expected one relation clause"):
            extract({**record(), "chunk_text": "未识别的句型。"})

    def test_ambiguous_layers_and_unsupported_sections(self):
        row = record()
        row["kg_payload"]["layers"]["knowledge_layer"] = {"entities": [], "triples": []}
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            build_graph([row])
        with self.assertRaisesRegex(ValueError, "unknown section"):
            build_graph([{**record(), "chunk_directory_type": "目录"}])
        with self.assertRaisesRegex(ValueError, "prompt_type"):
            build_graph([{**record(), "prompt_type": "conclusion_kg"}])

    def test_rule_scope_and_independent_views(self):
        row = record()
        with self.assertRaisesRegex(ValueError, "expected one relation clause"):
            extract({**row, "chunk_text": "文集收录了甲采用了乙。"})
        row["traditional"]["entities"][0]["name"] = "新名称"
        self.assertEqual(
            row["kg_payload"]["layers"]["entity_layer"]["entities"][0]["name"], "儿童血流感染综述"
        )

    def test_model_adapter_separates_tasks(self):
        chunk = next(read_chunks(ROOT / "examples/10.1186_s13756-018-0422-1.md"))
        reference = extract(chunk)
        calls = []

        def complete_json(task, prompt):
            self.assertIn(chunk["chunk_text"], prompt)
            calls.append(task)
            return reference["traditional" if task == "traditional" else "kg_payload"]

        self.assertEqual(extract(chunk, complete_json), reference)
        self.assertEqual(calls, ["traditional", "review_kg"])

    def test_cli_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b, rows = (Path(tmp) / name for name in ["a.json", "b.json", "records.jsonl"])
            cmd = [sys.executable, "-m", "gpas_kg"]
            for args in [["--records", rows, "--output", a], ["--replay", rows, "--output", b]]:
                subprocess.run(cmd + args, check=True, capture_output=True, cwd=ROOT)
            self.assertEqual(json.loads(a.read_bytes()), json.loads(b.read_bytes()))
            before = rows.read_bytes()
            run = subprocess.run(
                cmd + ["--replay", rows, "--output", rows],
                cwd=ROOT,
                check=False,
                capture_output=True,
            )
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(rows.read_bytes(), before)
