"""Route article sections to the GPAS graph layers."""

import re
from pathlib import Path

ROUTES = {
    "前言": ("review_kg", "entity_layer", ("claim_layer", "timeline_layer")),
    "实验方法和结果分析": ("experiment_kg", "knowledge_entity_layer", ("activity_process_layer",)),
    "结论与讨论": ("conclusion_kg", "knowledge_triple_layer", ("star_5d_layer",)),
}

# Controlled language for the offline extractor.
VERBS = {
    "收录了": "CONTAINS",
    "纳入了": "CONTAINS",
    "采用了": "USES",
    "引用了": "CITES",
    "报告了": "REPORTS",
    "关注了": "TRACKS",
    "记录了": "TRACKS",
    "评估了": "TRACKS",
    "比较了": "COMPARES",
}
CLAUSE = re.compile(r"([^，。！？；]+?)(" + "|".join(VERBS) + r")([^，。！？；]+)")
SECTION = re.compile(r"## (.+?)(?: \[(chunk:\d+)\])?")

# Literal terms in the published abstracts. A mention alone implies no causal relation.
TERMS = {
    "Pathogen": (
        "Acinetobacter baumannii",
        "Candida albicans",
        "Clostridioides difficile",
        "Enterococcus faecium",
        "Escherichia coli",
        "Salmonella typhi",
        "Staphylococcus aureus",
        "Streptococcus pneumoniae",
    ),
    "Disease": (
        "bloodstream infection",
        "bloodstream infections",
        "healthcare-associated infections",
        "pneumonia",
        "sepsis",
        "urinary tract infection",
    ),
    "Infection_Control": ("infection prevention and control", "surveillance"),
}
TERM_TYPES = {term.casefold(): kind for kind, terms in TERMS.items() for term in terms}
MENTION = re.compile(r"\b(?:" + "|".join(map(re.escape, TERM_TYPES)) + r")\b", re.IGNORECASE)


def read_chunks(path: Path):
    """Keep numbered corpus excerpts intact. Otherwise emit one chunk per body line."""
    section = source = None
    index = 0
    block = []

    def passage(suffix, text):
        if not text:
            raise ValueError(f"{path.name}: empty passage {suffix}")
        return {
            "article_id": path.stem,
            "chunk_id": f"{path.stem}:{suffix}",
            "chunk_directory_type": section,
            "chunk_text": text,
        }

    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = line.strip()
        heading = SECTION.fullmatch(text)
        if heading:
            if source:
                yield passage(source, "\n".join(block).strip())
                block.clear()
            section, source = heading.groups()
            if section not in ROUTES:
                raise ValueError(f"{path.name}:{line_no} unknown section {section!r}")
        elif source:
            block.append(line)
        elif not text or text.startswith("# ") or (section is None and text.startswith("> ")):
            continue
        elif section is None:
            raise ValueError(f"{path.name}:{line_no} missing section heading")
        else:
            index += 1
            yield passage(f"chunk:{index:04d}", text)
    if source:
        yield passage(source, "\n".join(block).strip())


def _entity(label, name):
    kind = "Indicator"
    if name.endswith(("调查", "综述", "年报", "简报", "论文")):
        kind = "Literature_Source"
    elif name.endswith(("问卷", "提纲")):
        kind = "Survey_Instrument"
    return {"id": label, "name": name, "type": kind}


def _rules(chunk, layer):
    text = chunk["chunk_text"]
    # Keep the whole passage for evidence, but anchor the edge to one clause.
    match = CLAUSE.search(text)
    if not match:
        mentions = {}
        for found in MENTION.finditer(text):
            name = found.group()
            mentions.setdefault(name.casefold(), name)
        if mentions:
            entities = [{"id": "DOC", "name": chunk["article_id"], "type": "Literature_Source"}]
            for i, (term, name) in enumerate(mentions.items(), 1):
                entities.append({"id": f"ENT_{i:03d}", "name": name, "type": TERM_TYPES[term]})
            return _views_for_targets(entities, "MENTIONS", layer)
    if not match or sum(text.count(verb) for verb in VERBS) != 1:
        raise ValueError(f"{chunk['chunk_id']}: expected one relation clause per line")
    subject, verb, obj = (part.strip() for part in match.groups())
    objects = [part.strip() for part in obj.split("、")]
    if not subject or not all(objects):
        raise ValueError(f"{chunk['chunk_id']}: empty relation endpoint")
    entities = [_entity(f"ENT_{i:03d}", name) for i, name in enumerate([subject, *objects], 1)]
    flat, structured = _views_for_targets(entities, VERBS[verb], layer)
    layers = structured["layers"]
    ids = [entity["id"] for entity in entities]
    if layer == "entity_layer":
        layers["claim_layer"] = {
            "claims": [
                {
                    "id": "CLAIM_001",
                    "statement": text,
                    "type": "known_fact",
                    "subject_entity": ids[0],
                    **({"object_entity": ids[1]} if len(objects) == 1 else {}),
                    "related_entities": ids,
                }
            ]
        }
    elif layer == "knowledge_entity_layer":
        layers["activity_process_layer"] = {
            "activities": [{"id": "ACT_001", "name": verb, "inputs": ids, "outputs": []}],
            "data_flow": [],
        }
    else:
        layers["star_5d_layer"] = {
            "entities": [{"id": "S1", "name": text, "type": "S (Core assertion)"}],
            "relations": [],
        }
    return flat, structured


def _views_for_targets(entities, predicate, layer):
    source, *targets = [entity["id"] for entity in entities]
    flat = {
        "entities": [item.copy() for item in entities],
        "relations": [
            {"source": source, "relation_type": predicate, "target": target} for target in targets
        ],
    }
    knowledge = {
        "entities": entities,
        "triples": [
            {"subject_id": source, "predicate": predicate, "object_id": target}
            for target in targets
        ],
    }
    return flat, {"layers": {layer: knowledge}}


def prompts(section, text):
    """Build the two JSON extraction requests for a caller-supplied model."""
    task, layer, auxiliary = ROUTES[section]
    shared = (
        "依据给定段落抽取作者明确陈述的有向关系，保留限定与否定。只返回 JSON。"
        "实体字段为 id、name、type，name 使用原文连续片段，端点用段内实体 id。"
        "证据不足时保留对象结构，对应列表返回空数组。\n"
    )
    rules = {
        "review_kg": "用 claims 记录 id、statement、type 和 related_entities，用 periods 和 milestones 表达明确时间。",
        "experiment_kg": "用 activities 记录 id、name、inputs、outputs，用 data_flow 关联研究活动与结果。",
        "conclusion_kg": "用 entities、relations 表达断言 S、理论 T、假设 H、边界 A、缺口 R、外部锚点 Ext。",
    }
    return {
        "traditional": shared
        + "返回 entities 和 relations。关系字段为 source、relation_type、target。\n"
        + text,
        task: shared + f"返回 layers 对象。{layer} 含 entities 和 triples，"
        "三元组字段为 subject_id、predicate、object_id。"
        f"辅助层为 {'、'.join(auxiliary)}。{rules[task]}\n{text}",
    }


def extract(chunk, complete_json=None):
    """Return both extraction views. complete_json(task, prompt) returns a dict."""
    section = chunk["chunk_directory_type"]
    task, layer, _ = ROUTES[section]
    if complete_json is None:
        flat, structured = _rules(chunk, layer)
    else:
        requests = prompts(section, chunk["chunk_text"])
        flat = complete_json("traditional", requests["traditional"])
        structured = complete_json(task, requests[task])
    return {**chunk, "prompt_type": task, "traditional": flat, "kg_payload": structured}
