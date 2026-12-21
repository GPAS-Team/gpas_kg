"""Align typed entities, merge directed relations and retain evidence provenance."""

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from .extract import ROUTES

VOCABULARY = json.loads(Path(__file__).with_name("vocabulary.json").read_text(encoding="utf-8"))
TYPES = {
    label.casefold(): name
    for group in VOCABULARY["entity_types"].values()
    for name, zh in group.items()
    for label in (name, zh)
}
TYPES.update({name: name for name in VOCABULARY["structural_entity_types"]})
TYPES.update(microbiota="Microbiome", software="Software_Tool")
PREDICATES = {p for group in VOCABULARY["relation_types"].values() for p in group}
PREDICATES.update(VOCABULARY["structural_predicates"])
CORRECTIONS = {
    "ASSOCIATED": "ASSOCIATED_WITH",
    "ASSOCIATION": "ASSOCIATED_WITH",
    "CORRELATED_WITH": "CORRELATES_WITH",
    "BELONGS_TO": "IS_INSTANCE_OF",
    "INCLUDES": "CONTAINS",
    "包含": "CONTAINS",
    "使用": "USES",
    "关联": "ASSOCIATED_WITH",
    "统计相关关系（关联与预测）": "ASSOCIATED_WITH",
}
KNOWLEDGE_LAYERS = (
    "knowledge_triple_layer",
    "knowledge_entity_layer",
    "knowledge_layer",
    "entity_layer",
)


def stable_id(kind, *parts):
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return kind + "_" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def field(obj, *keys):
    if not isinstance(obj, dict):
        raise TypeError("expected an object")
    for key in keys:
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    raise ValueError("missing nonempty " + " or ".join(keys))


def predicate_type(value):
    if value.isascii():
        value = re.sub("[^A-Z0-9]+", "_", value.upper()).strip("_")
    if not value:
        raise ValueError("empty relation label")
    return CORRECTIONS.get(value, value)


def _views(row, auxiliary):
    """Keep auxiliary statements out of the semantic hop graph."""
    if "traditional" in row:
        yield "traditional", row["traditional"]
    if "kg_payload" not in row:
        if "traditional" not in row:
            raise ValueError("no extraction payload")
        return
    payload = row["kg_payload"]
    if not isinstance(payload, dict):
        raise TypeError("expected an object in kg_payload")
    layers = payload.get("layers", payload)
    if not isinstance(layers, dict):
        raise TypeError("expected an object in layers")
    names = [name for name in KNOWLEDGE_LAYERS if name in layers]
    if len(names) > 1:
        raise ValueError("ambiguous knowledge layers")
    if names:
        for key, value in layers.items():
            if key not in KNOWLEDGE_LAYERS and "layer" in key.casefold():
                auxiliary.append(
                    {
                        "article_id": row["article_id"],
                        "chunk_id": row["chunk_id"],
                        "layer_name": key,
                        "layer_payload": value,
                    }
                )
        yield names[0], layers[names[0]]
        return
    if "entities" in layers:
        yield "knowledge_layer", layers
        return
    raise ValueError("missing knowledge layer")


def _align(view, layer, ref, nodes, relations):
    if not isinstance(view, dict) or not isinstance(view.get("entities"), list):
        raise TypeError(f"{layer}: missing entities array")
    links = view.get("relations", view.get("triples"))
    if not isinstance(links, list):
        raise TypeError(f"{layer}: missing triples or relations array")
    local = {}
    for raw in view["entities"]:
        key = field(raw, "id", "entity_id")
        if key in local:
            raise ValueError(f"{layer}: duplicate local ID {key}")
        name = field(raw, "name", "text", "label")
        raw_type = field(raw, "type", "entity_type")
        kind = TYPES.get(raw_type.casefold(), raw_type)
        norm = name.casefold().strip(" .;:")
        if not norm:
            raise ValueError("empty normalized name")
        uid = stable_id("entity", kind, norm)
        local[key] = uid
        node = nodes.setdefault(
            uid,
            {
                "id": uid,
                "canonical_name": name,
                "type": kind,
                "is_extension": kind not in TYPES.values(),
                "aliases": [],
                "mentions": [],
            },
        )
        if name != node["canonical_name"] and name not in node["aliases"]:
            node["aliases"].append(name)
        node["mentions"].append(
            {
                **ref,
                "layer": layer,
                "local_id": key,
                "raw_type": raw_type,
                "properties": raw.get("attributes", raw.get("properties", {})),
            }
        )
    for link in links:
        src = field(link, "source", "subject_id", "source_id", "subject")
        dst = field(link, "target", "object_id", "target_id", "object")
        if src not in local or dst not in local:
            raise ValueError(f"{layer}: unresolved endpoint in {src} -> {dst}")
        raw = field(link, "relation_type", "predicate", "relation")
        key = (local[src], predicate_type(raw), local[dst])
        relations[key].append(
            {**ref, "layer": layer, "raw_predicate": raw, "properties": link.get("properties", {})}
        )


def _primary(row, name, key):
    values = row.get(name, [])
    if isinstance(values, str):
        return values
    if not values:
        return ""
    if not isinstance(values, list):
        raise TypeError(f"{name} must be a string or list")
    return field(values[0], key)


def build_graph(records):
    nodes, chunks = {}, {}
    groups = defaultdict(list)
    auxiliary = []
    for row in records:
        doc, cid = field(row, "article_id"), field(row, "chunk_id")
        if cid in chunks:
            raise ValueError(f"duplicate chunk ID {cid}")
        section = field(row, "chunk_directory_type")
        ref = {"article_id": doc, "chunk_id": cid}
        try:
            if section not in ROUTES:
                raise ValueError(f"unknown section {section!r}")
            if "prompt_type" in row and row["prompt_type"] != ROUTES[section][0]:
                raise ValueError("prompt_type does not match section")
            field(row, "chunk_text")
            chunks[cid] = {
                **ref,
                "section": section,
                "text": row["chunk_text"],
                "topic": _primary(row, "chunk_topic", "parent_id"),
                "scene": _primary(row, "chunk_scene", "scene"),
            }
            for layer, view in _views(row, auxiliary):
                _align(view, layer, ref, nodes, groups)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{cid}: {exc}") from exc
    if not chunks:
        raise ValueError("no input chunks")

    # Name-based queries must distinguish homonyms with different entity types.
    kinds = defaultdict(set)
    for node in nodes.values():
        kinds[node["canonical_name"]].add(node["type"])
    for node in nodes.values():
        name = node["canonical_name"]
        node["label"] = name if len(kinds[name]) == 1 else f"{name} ({node['type']})"

    relations, edges = [], []
    for (src, predicate, dst), evidence in sorted(groups.items()):
        ids = sorted({item["chunk_id"] for item in evidence})
        rid = stable_id("relation", src, predicate, dst)
        relations.append(
            {
                "id": rid,
                "source_id": src,
                "relation_type": predicate,
                "target_id": dst,
                "is_extension": predicate not in PREDICATES,
                "support_chunks": ids,
                "support_docs": sorted({item["article_id"] for item in evidence}),
                "evidence": evidence,
            }
        )
        # One edge per supporting chunk even if both views recovered the same fact.
        for cid in ids:
            c = chunks[cid]
            edges.append(
                {
                    "subject": nodes[src]["label"],
                    "predicate": predicate,
                    "object": nodes[dst]["label"],
                    "article_id": c["article_id"],
                    "chunk_id": cid,
                    "relation_id": rid,
                    "topic": c["topic"],
                    "scene": c["scene"],
                    "layer": c["section"],
                }
            )
    return {
        "entities": list(nodes.values()),
        "relations": relations,
        "edges": edges,
        "chunks": list(chunks.values()),
        "auxiliary_layers": auxiliary,
    }
