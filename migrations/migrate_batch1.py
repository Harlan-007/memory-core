# -*- coding: utf-8 -*-
import sqlite3, sys
sys.stdout.reconfigure(encoding="utf-8")
DB = r"D:\C.H.I.N.A\Documents\memory-core-data\memory.db"
conn = sqlite3.connect(DB)
conn.execute("PRAGMA foreign_keys=ON")

E = [
# ---- 质量部 - 见证取样送检 ----
("质量部-见证取样送检", "钢筋取样资料全流程：从质量证明书 PDF/照片/随车标牌提取钢筋数据（炉号/规格/代表批量）→ build_rebar.py 生成两页取样工作簿（含两种送检口径、合并、小计）→ export_segments.py 按直径段导出高保真局部截图 → build_order.py 生成试验检测委托单 → build_cards.py 生成材料抽检数据卡 → build_witness.py 生成见证记录（自动分组合计组数并插入截图）。依据：rebar-witness-sampling SKILL.md。"),
("质量部-见证取样送检", "质量部交付硬规则：①只改用户明确要求的点，发现其他问题先提醒不动；②改个人文件前先备份并校验哈希；③定稿即清备份（删除 .bak_*）；④用前必重读最新文件（用户可能自行微调）；⑤技能与示例不写真实人员/项目/炉号/厂家/证书号，示例必须虚构。依据：SKILL.md 硬规则。"),
("质量部-见证取样送检", "质量部技术栈：本机 Python 用绝对路径 C:\\Users\\CHINA\\AppData\\Local\\Programs\\Python\\Python310\\python.exe，中文路径加 -X utf8；含原始图片的 XLSX 不让 Excel/editor_sdk 重新保存，直接改 OOXML 并做媒体字节级核验；含公式的工作簿整体重建或改源脚本，不用可能损坏公式的中间工具另存。依据：SKILL.md 硬规则 5/7。"),
# ---- TVBox - 蜘蛛源接入 ----
("TVBox-蜘蛛源接入", "TVBox spider 四类运行时可行性：HTTP 接口(type 0/1/4，MacCMS XML/JSON)已支持；drpy JS 源(type 3 .js，QuickJS/Node VM)可落地；drpy Python 源(type 3 .py)本机 Python 3.10 + requests 可跑；CatVod JAR(csp_*)需 Android Context + DexClassLoader，桌面端不可行，弃用。依据：B-阶段方案.md 调研结论。"),
("TVBox-蜘蛛源接入", "drpyS 引擎核心设计（参考 hjdhnx/drpy-node）：vm.createContext 沙箱注入 req/pdfh/pdfa/pd/jsp；字符串 DSL（'.list;.vod_name' 分号选择器管线）自动 HTML/JSON 解析；5 方法 home/homeVod/category/detail/search/play/proxy 全部函数级可当库嵌入。依据：B-阶段方案.md 二。"),
("TVBox-蜘蛛源接入", "TVBox 精简版方案：不完整复用 drpyS.js（避免 CryptoJS WASM/pako/JSON5 依赖），自建 sandbox.ts(vm 沙箱 + req 同步用 spawnSync+curl) + dsl.ts + runner.ts，覆盖约 90% drpy JS 源；site 配置 type=3 且 api 以 .js 结尾走 drpy runner。依据：B-阶段方案.md 三。"),
("TVBox-蜘蛛源接入", "TVBox 风险边界：drpy JS 的 req 是同步语义需 hack（spawnSync+curl 最稳）；CloudDrive SDK/WebSocket/OCR 源先不支持（报错降级为『该源需要高级能力』）；csp_ jar 源明确不支持；改动全在 type=3 分支，不影响已有 cms/html/json 源。依据：B-阶段方案.md 五。"),
# ---- EchoMusic - 开发 ----
("EchoMusic-开发", "续播桶模型：resumePositions 记每个桶(entry)听到哪，entry=single 或 kind:id(album/artist/playlist/audiobook)；只有详情页点播才认领桶(resumeClaim)，搜索/收藏/歌词搜索/推荐/历史/随机播放一律记单曲线。常量：RESUME_MIN_DURATION_SEC=30、RESUME_REWIND_SEC=3、RESUME_END_GUARD_SEC=1、RESUME_MAX_PER_KIND=20(LRU)。依据：docs/resume-playback.md。"),
("EchoMusic-开发", "续播归属优先级：一次播放命中多个桶时按 有声>歌手>专辑>歌单(RESUME_SCOPE_PRIORITY) 取；有声桶出现时同 id 专辑桶被删(dedupeAlbumAudiobookScopes，单向)；一条线只记最后一次在该桶播到哪，换集立即改指向新曲目从 0 起算。依据：docs/resume-playback.md。"),
("EchoMusic-开发", "壁纸帧率契约(2.3.3 起)：fps 是上限非保证值(屏幕刷新率更低时以刷新率为准)；frozen=true 完全停帧；fps:0=不限 ≠ 暂停(暂停看 frozen)。冻结期 Canvas/WebGL/WebAnimations 不会自己停，插件必须按契约处理；iframe 里需父窗口 postMessage 转达事件。依据：docs/wallpaper-frame-contract.md。"),
("EchoMusic-开发", "任务栏子窗口坑(Electron 43.7.6/Win11 build 26100)：缺 WS_EX_LAYERED 会静默杀掉所有鼠标输入(窗口仍正常绘制，易误诊)；必须先 SetParent 再加 WS_EX_LAYERED，顺序反了输入不生效；explorer 的 UIA 对子窗口发 WM_GETOBJECT 会挂起 explorer。依据：docs/taskbar-child-window-pitfalls.md。"),
("EchoMusic-开发", "打包依赖规则：渲染器/歌词/插件窗口的依赖放 devDependencies(Vite 已打进 dist)；主进程/preload 依赖(font-list、music-metadata)必须放 dependencies；ieee754、ms 是显式生产依赖 workaround(对比包会漏这些共享传递依赖)。依据：docs/packaging.md。"),
]

for tag, content in E:
    cur = conn.execute("INSERT INTO entries(content, tag, status) VALUES(?,?,?)", (content, tag, "final"))
    eid = cur.lastrowid
    conn.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) VALUES(?,1,?,'migrate-batch1')", (eid, content))
conn.commit()
print("=== 迁移统计 ===")
for tag, cnt in conn.execute("SELECT tag, COUNT(*) FROM entries GROUP BY tag ORDER BY tag"):
    print(f"{tag}: {cnt} 条")
print("总条目:", conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])
conn.close()
