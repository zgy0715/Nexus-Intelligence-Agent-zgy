"""RAG 中文评测：Recall@K / MRR / 来源覆盖 / 引用标注 / 无答案处理。

用法（需要已采集并索引测试语料，且 Embedding 模型可用）：
    python scripts/eval_rag.py --qa eval/qa_sample.json --project <id> --out ../docs/eval-report.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qa", default="eval/qa_sample.json")
    ap.add_argument("--project", default="default")
    ap.add_argument("--out", default="../docs/eval-report.json")
    ap.add_argument("--with-answers", action="store_true", help="调用模型生成答案并评估引用/无答案")
    ap.add_argument("--top-k", type=int, default=5)
    args = ap.parse_args()

    qa_path = Path(args.qa)
    if not qa_path.is_absolute():
        qa_path = Path(__file__).resolve().parent.parent / qa_path
    qa = json.loads(qa_path.read_text(encoding="utf-8"))

    from nia.rag.rag_engine import get_rag_engine

    engine = get_rag_engine()
    rows = []

    async def answer_question(q: str) -> dict:
        parts, sources, mode = [], [], "chat"
        async for chunk in engine.aquery_stream(q, project_id=args.project, knowledge_only=True):
            if chunk["type"] == "sources":
                sources = chunk.get("sources") or []
            elif chunk["type"] == "delta":
                parts.append(chunk.get("text") or "")
            elif chunk["type"] == "done":
                mode = chunk.get("mode", mode)
        return {"answer": "".join(parts), "sources": sources, "mode": mode}

    for item in qa:
        t0 = time.time()
        retrieval = engine.retrieve(item["question"], project_id=args.project)
        results = retrieval.get("results") or []
        urls = [r.get("url") or "" for r in results]
        expected = item.get("expected_urls") or []
        ranks = []
        for exp in expected:
            for rank, url in enumerate(urls, 1):
                if url.rstrip("/") == exp.rstrip("/") or exp in url:
                    ranks.append(rank)
                    break
        recall_at = {k: any(r <= k for r in ranks) for k in (1, 3, 5)}
        coverage = (sum(1 for r in ranks if r) / len(expected)) if expected else None
        mrr = max((1.0 / r for r in ranks), default=0.0) if expected else None

        row = {
            "id": item.get("id"),
            "question": item["question"],
            "answerable": bool(item.get("answerable", True)),
            "retrieved_urls": urls[: args.top_k],
            "hit_ranks": ranks,
            "recall@1": recall_at[1],
            "recall@3": recall_at[3],
            "recall@5": recall_at[5],
            "source_coverage": coverage,
            "mrr": mrr,
            "retrieval_ms": round((time.time() - t0) * 1000, 1),
        }

        if args.with_answers:
            ans = asyncio.run(answer_question(item["question"]))
            text = ans["answer"] or ""
            answer_low = text.lower()
            if item.get("answerable", True):
                keyword_hit = any(k.lower() in answer_low for k in (item.get("expected_keywords") or []))
                row["answer"] = text[:600]
                row["mode"] = ans["mode"]
                row["citation_annotated"] = ("来源" in text) or ("[" in text and "]" in text)
                row["keyword_grounding"] = keyword_hit
                row["answer_ok"] = bool(ans["mode"] == "rag" and row["citation_annotated"] and keyword_hit)
            else:
                no_answer_ok = ans["mode"] == "insufficient" or any(tok in text for tok in ("没有找到", "没有相关", "不足", "无法回答"))
                row["answer"] = text[:300]
                row["mode"] = ans["mode"]
                row["no_answer_handled"] = bool(no_answer_ok)
                row["answer_ok"] = bool(no_answer_ok)
        rows.append(row)

    answerable_rows = [r for r in rows if r["answerable"]]
    no_answer_rows = [r for r in rows if not r["answerable"]]

    def avg(key, items=answerable_rows):
        vals = [r[key] for r in items if isinstance(r.get(key), (int, float, bool))]
        return round(sum(float(v) for v in vals) / len(vals), 4) if vals else None

    summary = {
        "qa_total": len(rows),
        "answerable_total": len(answerable_rows),
        "no_answer_total": len(no_answer_rows),
        "top_k": args.top_k,
        "recall@1": avg("recall@1"),
        "recall@3": avg("recall@3"),
        "recall@5": avg("recall@5"),
        "mrr": avg("mrr"),
        "source_coverage": avg("source_coverage"),
        "with_answers": bool(args.with_answers),
        "answer_ok_rate": avg("answer_ok") if args.with_answers else None,
        "no_answer_ok_rate": avg("no_answer_handled", no_answer_rows) if args.with_answers and no_answer_rows else None,
        "project": args.project,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    out = Path(args.out)
    if not out.is_absolute():
        out = Path(__file__).resolve().parent.parent / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "cases": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
