# -*- coding: utf-8 -*-
import sqlite3, sys
sys.stdout.reconfigure(encoding="utf-8")
DB = r"D:\C.H.I.N.A\Documents\memory-core-data\memory.db"
conn = sqlite3.connect(DB)
conn.execute("PRAGMA foreign_keys=ON")

E = [
# ---- TVBox 补充（tvbox-desktop-spider-runtime-integration 技能）----
("TVBox-蜘蛛源接入", "TVBox 接入固定管线 7 步：①证明 jar 不可行(Android dex+DexClassLoader+Context，Electron 是 Node/V8 拿不到) → ②Node 侧 rulekit 运行时(lib 三件套：模板.js/rulekit.js/cheerio，站点 js 首行 import makeRule/$js/muban，动态 import 加载) → ③源池摸底 → ④host 连通扫描 → ⑤home() 冒烟按内容量排序 → ⑥只写有内容的进 SPIDER_RULEKIT 预设 → ⑦重建主进程重启全链路验证。任何一步没做完就往下走，最后必表现为「站点加进去但点开是空的」。依据：tvbox 技能 SKILL.md。"),
("TVBox-蜘蛛源接入", "TVBox 关键坑：①远程 js 源当前 throw('远程 js 源下载暂未实现，请先用本地文件源')，api 只能写本地文件名；②仓库默认分支 master 不是 main，@main 取 jsdelivr 会 404 误判源已删；③源 js 内中文可能乱码，复制保持原字节不转码不格式化；④host 连通≠有内容，必须跑 home() 冒烟；⑤filters 有值≠源可用(class/list 双空是空壳)；⑥spiderRoot() 要认 dev(src/main/spider/lib) 和 build(resources/spider/lib) 两条路径，缺一条打包版必挂。依据：tvbox 技能 Pitfalls。"),
("TVBox-蜘蛛源接入", "TVBox 源池摸底法：GitHub API 先读 default_branch 确认真 master；jsdelivr 直链用 @master；404 分三种(分支错/目录前缀错/真不存在)分开验；按关键词粗筛品类(成人源 18哈/91porn/Missav/pornhub 标记 adult)。依据：tvbox 技能 step6。"),
("TVBox-蜘蛛源接入", "TVBox 实测：28 个能跑通 home() 调用的源里只有少数真有内容(如 13影片|9分类、7影片|6分类|5筛选)，其余多为 0；成人源 host 大多 FAIL(18哈可达，91porn/missav/pornhub 全 FAIL)，host 不可达不进预设；跑不出内容的源(dydhhy)删掉不留在预设当噪音。依据：tvbox 技能 step8-9。"),
# ---- 科技部 - 工法申报 ----
("科技部-工法申报", "科技部成果「梁板预制翼缘板止浆带施工技术」：解决预制梁翼缘板因梳齿型模板缺陷导致的漏浆问题(传统麻布/发泡胶逐个填塞效率低、振捣易脱落、形成隐蔽漏浆孔致蜂窝麻面)。主申报单位陕西路桥集团，项目太凤高速 TF-01。依据：科技部/tmp/A.txt、B.txt。"),
("科技部-工法申报", "止浆带施工关键技术 6 条：①止浆带材质选 PVC 纤维加强复合材料(受混凝土侧压力不变形、抗拉不撕破)；②宽度与湿接缝预埋环形钢筋上下层间距对应(可定制或采购常规剪裁)；③厚度 4-5mm、朝混凝土侧有规律凸点粗糙面(成型均匀凹凸麻面提高湿接缝粘结)；④φ8 钢筋夹具固定密贴在梳齿型模板内侧；⑤顶板振捣完成收面前及时取夹具、木模轻拍密实抹平；⑥拆模时小锤轻敲拆除(不蛮拉)、清洗检查完整循环使用。依据：A.txt/B.txt 关键技术。"),
("科技部-工法申报", "止浆带经济指标：太凤高速 TF-01 共 3593 片预制梁，止浆带采购约 8.6 万元；传统发泡胶每片 8 桶×13 元=37.3 万元，直接节约 28.7 万元；基本免除发泡胶建筑垃圾。依据：A.txt 技术经济指标。"),
("科技部-工法申报", "工法申报交付物 4 份 docx：1-工法文本（报送版）、2-企业级工法申报书（报送版）、4-应用证明及效益证明（盖章用）、工艺图示与应用照片；用 Python 脚本(gen_*.py/build_docx.py/draw_fig*.py)自动化生成并做版本对比(cmp*.py)与备份(bak)。依据：科技部/交付-工法申报材料（报送版）目录。"),
# ---- 技术部 - 标准规范 ----
("技术部-标准规范", "技术部工作依据 3 个标准：GB-T 13912-2020 金属覆盖层钢铁制件热浸镀锌层技术要求及试验方法；GB-T 5023.3-2008 额定电压450-750V及以下聚氯乙烯绝缘电缆 第3部分 固定布线用无护套电缆；JC-T 547-2017 陶瓷砖胶粘剂。存放 D:\\C.H.I.N.A\\Documents\\deepseek-harness\\技术部\\。具体用途待补(此前未建记忆空间，需从会话/工作记录确认)。"),
]

for tag, content in E:
    cur = conn.execute("INSERT INTO entries(content, tag, status) VALUES(?,?,?)", (content, tag, "final"))
    eid = cur.lastrowid
    conn.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) VALUES(?,1,?,'migrate-batch2')", (eid, content))
conn.commit()
print("=== 迁移统计（累计）===")
for tag, cnt in conn.execute("SELECT tag, COUNT(*) FROM entries GROUP BY tag ORDER BY tag"):
    print(f"{tag}: {cnt} 条")
print("总条目:", conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])
conn.close()
