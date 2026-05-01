from __future__ import annotations

import re

_WHITESPACE_RE = re.compile(r"\s+")
_NON_ALNUM_RE = re.compile(r"[^0-9A-Z]+")


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    collapsed = _WHITESPACE_RE.sub(" ", value.strip().upper())
    return _NON_ALNUM_RE.sub(" ", collapsed).strip()


def contains_normalized_keyword(haystack: str | None, keyword: str) -> bool:
    normalized_keyword = normalize_text(keyword)
    if not normalized_keyword:
        return False
    return normalized_keyword in normalize_text(haystack)


def any_keyword_matches(haystacks: list[str | None], keywords: list[str]) -> bool:
    return any(
        contains_normalized_keyword(haystack, keyword)
        for haystack in haystacks
        for keyword in keywords
    )


def all_keywords_match(haystacks: list[str | None], keywords: list[str]) -> bool:
    """要求每个关键词都至少命中一次，用于更严格的 contains_all 规则。"""

    normalized_haystacks = [normalize_text(haystack) for haystack in haystacks]
    return all(
        (normalized_keyword := normalize_text(keyword)) != ""
        and any(normalized_keyword in haystack for haystack in normalized_haystacks)
        for keyword in keywords
    )


def regex_keyword_matches(haystacks: list[str | None], keywords: list[str]) -> bool:
    """按原始文本执行 regex 规则，并把非法模式安全降级为“不命中”。

    这里故意不走 `normalize_text()`，因为 regex 作者需要直接控制边界、分组与转义。
    对非法模式选择返回 `False` 而不是抛异常，是为了避免单条坏规则把整批分类任务打断。
    """

    for keyword in keywords:
        try:
            pattern = re.compile(keyword, re.IGNORECASE)
        except re.error:
            return False
        if any(haystack and pattern.search(haystack) for haystack in haystacks):
            return True
    return False
