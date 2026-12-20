"""Deterministic Chinese evidence ranking and bounded, source-local context."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from kaoyan.rag.embeddings import Hit

# Terms referring to the same admission policy, without adding school-specific rules.
_POLICY = (
    (
        ("占比", "权重", "怎么算", "怎么计算", "总成绩", "综合成绩", "几比几"),
        ("总成绩", "综合成绩", "加权", "占比", "权重", "折算", "%"),
    ),
    (("复试形式", "复试内容", "复试考", "面试", "笔试", "机试"), ("面试", "笔试", "机试", "复试内容", "考核方式")),
    (("同等学力", "加试"), ("同等学力", "加试")),
    (("调剂",), ("调剂",)),
    (("学费", "多少钱", "收费"), ("学费", "收费标准", "元/年", "元/生")),
    (("奖学金", "补助", "助学金"), ("奖学金", "助学金", "奖助")),
    (("报考条件", "能不能报", "可以报"), ("报考条件", "须符合", "报名条件", "学历")),
    (("学制", "读几年"), ("学制", "学习年限")),
    (("资格审查", "提交材料", "交什么", "带什么"), ("资格审查", "材料", "原件", "复印件")),
    (("不予录取", "淘汰", "不及格", "不合格"), ("不予录取", "不合格", "低于", "未达到")),
    (("差额", "复试比例"), ("差额", "复试比例", "复试人数")),
)
_CODE = re.compile(r"(?<![\dA-Z])\d{4}[A-Z\d]\d(?![\dA-Z])")
_YEAR = re.compile(r"(?<!\d)20\d\d(?!\d)")


def _grams(text: str) -> set[str]:
    return set(re.findall(r"(?=([一-鿿]{2}))", text))


def rerank_evidence(query: str, items: list[dict[str, Any]]) -> None:
    """Blend reciprocal rank with coverage and exact terms from the original question."""
    terms = _grams(query)
    codes = set(_CODE.findall(query.upper()))
    years = set(_YEAR.findall(query))
    concepts = [words for hints, words in _POLICY if any(h in query for h in hints)]
    scale = max(item["score"] for item in items)
    for item in items:
        hit: Hit = item["hit"]
        text, meta = hit.text, hit.metadata
        college = re.sub(r"^\d+|[（(].*$", "", str(meta.get("college") or "")).strip()
        coverage = len(terms & _grams(text)) / max(len(terms), 1)
        score = 0.45 * item["score"] / scale + 0.55 * coverage
        if college.endswith(("学院", "研究院")) and college in query:
            score += 0.35
        if codes and any(code in text for code in codes):
            score += 0.2
        if len(years) == 1 and meta.get("year"):
            score += 0.15 if str(meta["year"]) in years else -0.2
        if concepts:
            score += 0.5 * sum(any(word in text for word in words) for words in concepts) / len(concepts)
        item["score"] = score * (0.5 if meta.get("redacted") else 1.0)


def page_context(hits: list[Hit], chunks: list[dict[str, Any]], limit: int = 400) -> list[Hit]:
    """Include at most one neighbour on each side, never across a page or version boundary."""
    positions = {row["chunk_id"]: i for i, row in enumerate(chunks)}
    out = []
    for hit in hits:
        i = positions.get(hit.chunk_id)
        if i is None or not hit.metadata.get("doc_id") or hit.metadata.get("redacted"):
            out.append(hit)
            continue
        pieces = []
        ids = []
        for j in range(max(i - 1, 0), min(i + 2, len(chunks))):
            row = chunks[j]
            if (
                row["page"] != hit.page
                or row["source"] != hit.source
                or any(
                    row.get(key) != hit.metadata.get(key)
                    for key in ("doc_id", "year", "school", "doc_type", "redacted")
                )
            ):
                continue
            text = row["text"]
            pieces.append(text[-limit:] if j < i else text[:limit] if j > i else text)
            ids.append(row["chunk_id"])
        if len(ids) > 1 and hit.chunk_id in ids:
            hit = replace(hit, text="\n".join(pieces), metadata={**hit.metadata, "context_chunk_ids": ids})
        out.append(hit)
    return out
