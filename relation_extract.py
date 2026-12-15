# -*- coding: utf-8 -*-
"""无 LLM 规则式关系三元组抽取：从条目正文抽 (head, rel, tail)。
博采 Graphiti 的关系抽取机制，用工程领域高频关系词的正则模式替代 LLM。"""
import re

_HEAD = r"[\u4e00-\u9fa5A-Za-z0-9/\u00b7\u00b0. -]"
_TAIL = r"[\u4e00-\u9fa5A-Za-z0-9/\u00b7\u00b0. -]"
_STOP = r"[。；，,）)（的]|$"

_REL_RULES = [
    ("requires", [
        r"(" + _HEAD + r"{2,24}?)(?:应满足|应符合|不得低于|不得大于|不得小于|不大于|不小于|应达到|养护龄期为|不应小于)\s*" + r"(" + _TAIL + r"{2,40}?)(?=" + _STOP + r")",
    ]),
    ("used_for", [
        r"(" + _HEAD + r"{2,20}?)(?:用于|适用于|用来)\s*" + r"(" + _TAIL + r"{2,40}?)(?=" + _STOP + r")",
    ]),
    ("follows", [
        r"(" + _HEAD + r"{2,24}?)(?:依据|按照|采用|执行)\s*" + r"(" + _TAIL + r"{2,40}?)(?=" + _STOP + r")",
    ]),
    ("batch_of", [
        r"每\s*\d+\s*个?" + r"(" + _HEAD + r"{1,12}?)(?:作为一个|为一个|作为|为一)" + r"(" + _TAIL + r"{1,20}?)(?=" + _STOP + r")",
    ]),
]

_TRIM_TAIL = "的的了和与及或是在以于为必须应需应当须全数逐个"
_TRIM_HEAD = "的的了和与及或是在以于为"
def _clean(s):
    s = s.strip()
    while s and s[-1] in _TRIM_TAIL:
        s = s[:-1]
    while s and s[0] in _TRIM_HEAD:
        s = s[1:]
    return s

def extract_relations(text):
    out = []
    seen = set()
    for rel, pats in _REL_RULES:
        for p in pats:
            for m in re.finditer(p, text):
                h, t = _clean(m.group(1)), _clean(m.group(2))
                if not h or not t or h == t:
                    continue
                if len(h) < 2 or len(t) < 2:
                    continue
                key = (h, rel, t)
                if key not in seen:
                    seen.add(key)
                    out.append((h, rel, t))
    return out
