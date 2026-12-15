# -*- coding: utf-8 -*-
"""反矛盾准入：抽实体名（材料/构件/组件），拒掉「同主题但不同物件」的错配。
抄 Memory Brain semantic_relevance 思路：显式标识符 + 类别，高相似但不同物件 → 降权。"""

# 显式词典（易混实体，手工维护；遇到新的易混对往这里加）
ENTITY_DICT = {
    # 材料（质量部/科技部）
    "止浆带": "material", "止水带": "material", "密封带": "material",
    "发泡胶": "material", "结构胶": "material", "密封胶": "material", "植筋胶": "material", "环氧胶": "material",
    "钢筋": "material", "盘螺": "material", "直螺纹": "material", "箍筋": "material", "环形钢筋": "material",
    "PVC纤维": "material", "外加剂": "material", "减水剂": "material", "防水剂": "material", "膨胀剂": "material",
    "混凝土": "material", "砂浆": "material",
    # 构件
    "翼缘板": "struct", "梳齿型模板": "struct", "模板": "struct", "楼板": "struct", "湿接缝": "struct",
    # 组件（开发）
    "续播桶": "component", "壁纸": "component", "任务栏窗口": "component", "歌词窗口": "component",
    "卡片": "component", "抽屉": "component", "面板": "component",
}

# 规则兜底：后缀词（长优先）。前缀取向前 1-3 个汉字。
SUFFIX_CLASS = {
    "混凝土": "material", "砂浆": "material",
    "胶": "material", "带": "material", "筋": "material", "剂": "material", "浆": "material",
    "板": "struct",
    "桶": "component", "窗口": "component", "壁纸": "component", "卡片": "component", "面板": "component",
}

# 工艺/检测/规范类（质量部/科技部）：无名词后缀，直接词典匹配
PROCESS_DICT = {
    "焊接": "process", "对焊": "process", "压焊": "process", "电弧焊": "process", "闪光对焊": "process",
    "镀锌": "process", "热浸镀锌": "process", "验收": "process", "检测": "process", "检验": "process",
    "试验": "process", "取样": "process", "送检": "process", "养护": "process", "拉伸": "process",
    "弯折": "process", "轴线偏移": "process", "接头": "process", "焊缝": "process", "焊工": "process",
    "标准": "process", "规范": "process", "强度": "process", "试块": "process", "试件": "process",
    "检验批": "process", "抗拉强度": "process", "镀层": "process",
}

_hanzi = lambda ch: '\u4e00' <= ch <= '\u9fff'
import jieba
import re

# 英文技术词停用表：太泛的通用词/协议/语法词不当实体（class='tech'）
TECH_STOP = {
    "http", "https", "json", "xml", "html", "css", "js", "ts", "node", "vm", "python", "api",
    "dsl", "req", "home", "host", "main", "master", "dist", "ms", "curl", "jar", "csp", "ui",
    "os", "sd", "pc", "get", "post", "set", "new", "the", "a", "an", "and", "or", "in", "on",
    "of", "to", "for", "with", "type", "class", "self", "true", "false", "null", "none", "ok",
    "fail", "error", "list", "dict", "wasm", "npm", "yarn", "pnpm", "git", "file", "data",
    "text", "src", "run", "code", "test", "web", "app", "dev", "use", "has", "can", "not",
    "from", "into", "via", "per", "res", "key", "val", "str", "int", "def", "std", "stdout",
    # 文件系统/路径/文件类型噪音（条目内容常含 Windows 路径与文档名）
    "appdata", "users", "china", "local", "documents", "program", "files", "windows",
    "programdata", "roaming", "desktop", "download", "cache", "temp", "docx", "txt", "pdf",
    "xlsx", "pptx", "exe", "dll", "zip", "gz", "tar", "docs", "skill", "build", "context",
    "android", "node_modules", "user", "admin", "default", "config", "package", "version",
    "name", "path", "dir", "root", "folder", "filename", "source", "target", "output", "input",
    # 短碎片/截断/通用标识符（pd=pdfh截断、lo=Local截断、md=markdown、py=python 等）
    "pd", "lo", "md", "id", "py", "bak", "lib", "sdk", "tmp", "entry", "kind", "site", "detail",
    "play", "search", "import", "throw", "resources", "requests", "runner", "value", "result",
    "return", "args", "kwargs", "item", "items", "count", "size", "len", "min", "max", "index",
}

# 英文标识符正则：字母开头，含数字/下划线/连字符（drpy-node、WS_EX_LAYERED、CryptoJS）
# 标准号归一：GB/T、GB-T、JC/T 等变体统一（同一标准别分裂成 gb/gb-t 两个实体）
_STD_NORM = {"gb": "gb-t", "gbt": "gb-t", "jc": "jc-t", "jct": "jc-t"}
_ALIAS_NORM = {"drpys": "drpy", "resumepositions": "resume-playback"}

_TECH_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*[A-Za-z0-9]")  # 末尾必须是字母数字，避免 WS_EX_LAYERED→ws_/ex_、tvbox-→tvbox- 这类碎片；中间 _/- 保留（drpy-node）

def extract_entities(text):
    """返回 {entity_name: class}。词典优先，规则兜底。"""
    if not text:
        return {}
    ents = {}
    # 1) 词典匹配（长名优先，避免"止浆带"被"带"规则先吃）
    for name, cls in sorted(ENTITY_DICT.items(), key=lambda x: -len(x[0])):
        if name in text:
            ents[name] = cls
    # 2) jieba 分词 + 后缀匹配（用分词边界，不盲目向前取字——避免「制翼缘板」「受混凝土」「中多个桶」这类跨词垃圾）
    for word in jieba.lcut(text):
        word = word.strip()
        if len(word) < 2:
            continue
        for suf, cls in sorted(SUFFIX_CLASS.items(), key=lambda x: -len(x[0])):
            if word.endswith(suf) and word != suf:
                # 子串检查：跳过已匹配词典词的片段
                if word not in ents and not any(word in e and word != e for e in ents):
                    ents[word] = cls
                break
    # 3) 工艺/检测词典匹配（焊接/镀锌/验收/试验等，无名词后缀）
    for name, cls in sorted(PROCESS_DICT.items(), key=lambda x: -len(x[0])):
        if name in text:
            ents[name] = cls
    # 4) 英文技术词（class='tech'）：TVBox/drpyS/CryptoJS/Electron 等，让规则/结论类条目也有细粒度实体
    for m in _TECH_RE.findall(text):
        w = m.lower()
        w = _STD_NORM.get(w, w)
        w = _ALIAS_NORM.get(w, w)
        if w not in TECH_STOP and w not in ents:
            ents[w] = "tech"  # 统一小写，避免 TVBox/tvbox 分裂成两个实体
    return ents

def gate(query_ents, cand_ents):
    """冲突判定：候选含 query 实体→相关不冲突；候选不含 query 实体但有同类不同名实体→冲突。
    返回 (conflict: bool, query_entity, cand_entity)。"""
    if any(q in cand_ents for q in query_ents):
        return (False, None, None)
    for q, qc in query_ents.items():
        for c, cc in cand_ents.items():
            if qc == cc and q != c and q not in c and c not in q:
                return (True, q, c)
    return (False, None, None)
