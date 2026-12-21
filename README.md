# GPAS Knowledge Graph

GPAS links entity relations to the passages that support them. A reader can trace a relation across papers, inspect the original sentences and check how each paper qualifies its claims.

## Build a graph from published abstracts

Run the following commands from the repository root with Python 3.10 or later. The offline example uses the standard library and three [abstract excerpts](examples) from the GPAS literature corpus.

```bash
python -m gpas_kg --records outputs/records.jsonl --output outputs/graph.json
python -m gpas_kg --replay outputs/records.jsonl --output outputs/replayed.json
python -m unittest discover -s tests -v
```

The first command matches pathogen names, infections and surveillance terms in the source text. It produces 19 entities and 20 `MENTIONS` relations. The second command reconstructs the same graph from the saved records.

For example, [Chiang et al. (2018)](examples/10.1186_s13756-018-0422-1.md) and [Droz et al. (2019)](examples/10.1186_s13756-019-0673-5.md) both mention *Escherichia coli*. Find the two edges with this object and use their `chunk_id` values to compare the original passages in `chunks`. The third excerpt, from [Huis et al. (2020)](examples/10.1186_s13756-019-0667-3.md), describes a national survey of infection prevention in Dutch hospitals.

The authors published all three articles under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Each file links to the paper and includes the beginning of its abstract through selected results. The GPAS headings identify source passages. Text extraction may change spacing and quotation marks.

## Rebuild a graph from literature annotations

Download **gpas_kg_samples** from [Google Drive](https://drive.google.com/drive/folders/1SzQNZY3S9SlPiSh5Bc-duICx9hvEr3-o) to a location of your choice. In Bash, run the following command from the downloaded folder to save its location.

```bash
export KG_SAMPLES="$PWD"
```

In the same shell, switch to the repository root. The first command replays the annotated passages. The second runs dictionary matching on the downloaded copies of the three abstracts.

```bash
python -m gpas_kg --replay "$KG_SAMPLES/kg_extraction.jsonl" --output outputs/literature.json
python -m gpas_kg --articles "$KG_SAMPLES"/articles/*.md --output outputs/abstracts.json
```

The annotation file contains 32 passages from 28 papers about infections, surveillance and clinical outcomes. Its 61 triples yield 80 entities, 59 distinct relations and 61 evidence edges. For instance, two papers link group B streptococcus to sepsis and meningitis. Inspect each sentence to see the population and qualifications stated by its authors.

To replay your own extractions, supply a UTF-8 JSON Lines file that follows the [record schema](gpas_kg/record.schema.json). Each line represents one passage with `article_id`, a globally unique `chunk_id`, `chunk_directory_type`, `chunk_text` and `kg_payload`. The optional `traditional` object holds a second view of local entities and directed relations.

## Extract from Markdown

Pass one or more UTF-8 Markdown files to `--articles`. Give each file a distinct stem, which becomes its `article_id`. The reader skips the title and attribution above the first section.

```bash
python -m gpas_kg --articles examples/10.1186_s13756-018-0422-1.md --output outputs/chiang.json
```

Use a level-two heading from the table below. An explicit passage number such as `## 前言 [chunk:0002]` keeps all following paragraphs together until the next section and preserves the corpus identifier. The GPAS corpus classifies the three abstracts under `前言`. With plain section headings, each nonempty body line becomes a separate passage numbered in document order.

The [offline extractor](gpas_kg/extract.py) recognizes a small dictionary of English terms and a controlled Chinese grammar. In English excerpts it links the article ID to each distinct term found, preserving the first spelling. A `MENTIONS` edge records textual evidence only. Clinical relations in the literature example come from the saved annotations.

For controlled Chinese input, use one relation clause per line. Supported verbs are `收录了` and `纳入了` (contains), `采用了` (uses), `引用了` (cites), `报告了` (reports), `关注了`, `记录了` and `评估了` (tracks), and `比较了` (compares). Separate objects with `、` and use Chinese punctuation to separate the clause from any additional context. The extractor keeps the full passage as evidence.

For free text, supply a Python callback `complete_json(task, prompt)` that returns a decoded JSON object. The extractor calls it twice per passage, once for `traditional` and once for the section-specific task. The [prompt definitions](gpas_kg/extract.py) specify the expected fields.

```python
from pathlib import Path
from gpas_kg import build_graph, extract, read_chunks


def extract_article(path, complete_json):
    chunks = read_chunks(Path(path))
    return build_graph(extract(chunk, complete_json) for chunk in chunks)
```

## Section and layer schema

| Markdown heading | Task | Knowledge layer | Auxiliary information |
| --- | --- | --- | --- |
| `## 前言` (Introduction) | `review_kg` | `entity_layer` | `claim_layer` links statements to entities and references. `timeline_layer` records periods, milestones and their order. |
| `## 实验方法和结果分析` (Methods and results) | `experiment_kg` | `knowledge_entity_layer` | `activity_process_layer` links research activities to their inputs, outputs and data flow. |
| `## 结论与讨论` (Conclusions and discussion) | `conclusion_kg` | `knowledge_triple_layer` | `star_5d_layer` distinguishes assertions (S), theoretical interpretations (T), hypotheses (H), applicability (A), remaining gaps (R) and external references (Ext). |

Each `kg_payload.layers` object has one knowledge layer. It can also use the generic name `knowledge_layer`. Each triple contains a `predicate` and two local entity references, `subject_id` and `object_id`. Auxiliary layers retain their names and passage identifiers. Only entity relations contribute edges to multi-hop queries.

## Entity alignment and evidence

The [graph builder](gpas_kg/graph.py) resolves local identifiers within each passage and extraction view. It rejects duplicate local identifiers and missing endpoints. The [vocabulary](gpas_kg/vocabulary.json) covers entity types, predicate families and top-level topics. Alias rules map labels such as `microbiota` to `Microbiome` and `INCLUDES` to `CONTAINS`. The builder flags unfamiliar labels with `is_extension`.

- **Entities** merge when their canonical type and normalized name agree. Name comparison accounts for case, whitespace and selected punctuation. Homonyms with different types retain separate identifiers and type-qualified query labels.
- **Relations** merge by source ID, predicate and target ID. If both extraction views yield the same relation in a passage, `evidence` retains both observations. `support_chunks` and `support_docs` list unique passages and articles.
- **Query edges** contain one record for each relation and supporting passage. Use `relation_id` to find all evidence in `relations`. Each edge also carries the first top-level topic and scene when available.
