# 3d_export.py：3D 记忆空间导出——Three.js 自包含 HTML（实体=球体按类别分组，共现=边，可拖拽旋转）
import sqlite3, os, json, math

DATA = os.environ.get("MEMORY_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
DB = os.path.join(DATA, "memory.db")
COLORS = {"material": 0xff5555, "struct": 0x5588ff, "component": 0x55cc55, "other": 0xaaaaaa}

def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def export_3d(out_path=None):
    out = out_path or os.path.join(DATA, "3d.html")
    c = conn()
    ents = [dict(x) for x in c.execute(
        "SELECT e.name, e.class, COUNT(el.entry_id) AS n FROM entities e LEFT JOIN entity_links el ON el.entity_id=e.id GROUP BY e.id ORDER BY n DESC").fetchall()]
    links = c.execute("SELECT el.entry_id, en.name FROM entity_links el JOIN entities en ON en.id=el.entity_id").fetchall()
    by_entry = {}
    for entry_id, name in links:
        by_entry.setdefault(entry_id, set()).add(name)
    edges = {}
    for names in by_entry.values():
        names = sorted(names)
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                edges[(names[i], names[j])] = edges.get((names[i], names[j]), 0) + 1
    # 球面布局：按类别分纬度带，类内按名称散经度
    classes = {}
    for x in ents:
        classes.setdefault(x["class"] or "other", []).append(x)
    nodes = []
    cls_order = sorted(classes.keys())
    for ci, cls in enumerate(cls_order):
        items = classes[cls]
        lat = (ci / max(1, len(cls_order) - 1)) * math.pi - math.pi / 2 if len(cls_order) > 1 else 0.0
        for ni, x in enumerate(items):
            lon = (ni / max(1, len(items))) * 2 * math.pi
            nodes.append({"name": x["name"], "class": x["class"], "n": x["n"],
                          "x": round(math.cos(lat) * math.cos(lon), 3),
                          "y": round(math.sin(lat), 3),
                          "z": round(math.cos(lat) * math.sin(lon), 3),
                          "color": COLORS.get(x["class"], COLORS["other"])})
    elist = [{"a": a, "b": b, "w": w} for (a, b), w in edges.items()]
    data = {"nodes": nodes, "edges": elist}
    html = HTML_TEMPLATE.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    c.close()
    return {"ok": True, "file": out, "nodes": len(nodes), "edges": len(elist)}

HTML_TEMPLATE = '''<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>memory-core 3D 记忆空间</title>
<style>body{margin:0;background:#0a0a14;overflow:hidden;font-family:sans-serif}#info{position:fixed;top:10px;left:10px;color:#8899aa;font-size:13px;z-index:10}.label{color:#eef;font-size:12px;pointer-events:none;text-shadow:0 0 4px #000;white-space:nowrap}.legend{position:fixed;bottom:10px;left:10px;color:#8899aa;font-size:12px;z-index:10;line-height:1.6}</style></head>
<body>
<div id="info">memory-core 3D · 拖拽旋转 / 滚轮缩放 / 右键平移 · 球=实体(大小=出现次数)</div>
<div class="legend" id="legend"></div>
<script type="importmap">{"imports":{"three":"https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js","three/addons/":"https://cdn.jsdelivr.net/npm/three@0.160.0/examples/jsm/"}}</script>
<script type="module">
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { CSS2DRenderer, CSS2DObject } from 'three/addons/renderers/CSS2DRenderer.js';
const data = __DATA__;
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(60, innerWidth/innerHeight, 0.1, 100);
camera.position.set(2.6, 1.6, 2.6);
const renderer = new THREE.WebGLRenderer({antialias:true});
renderer.setSize(innerWidth, innerHeight);
renderer.setPixelRatio(devicePixelRatio);
document.body.appendChild(renderer.domElement);
const labelRenderer = new CSS2DRenderer();
labelRenderer.setSize(innerWidth, innerHeight);
labelRenderer.domElement.style.position = 'absolute';
labelRenderer.domElement.style.top = '0';
document.body.appendChild(labelRenderer.domElement);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
const pos = {};
data.nodes.forEach(n => { pos[n.name] = new THREE.Vector3(n.x, n.y, n.z); });
data.nodes.forEach(n => {
  const geo = new THREE.SphereGeometry(0.05 + n.n * 0.025, 24, 24);
  const mat = new THREE.MeshStandardMaterial({color: n.color, roughness: 0.3, metalness: 0.1});
  const m = new THREE.Mesh(geo, mat);
  m.position.set(n.x, n.y, n.z);
  scene.add(m);
  const div = document.createElement('div');
  div.className = 'label';
  div.textContent = n.name + ' (' + n.n + ')';
  const lab = new CSS2DObject(div);
  lab.position.set(n.x, n.y + 0.12 + n.n * 0.03, n.z);
  scene.add(lab);
});
const lineMat = new THREE.LineBasicMaterial({color:0x335577, transparent:true, opacity:0.5});
data.edges.forEach(e => {
  if (!pos[e.a] || !pos[e.b]) return;
  const geo = new THREE.BufferGeometry().setFromPoints([pos[e.a], pos[e.b]]);
  scene.add(new THREE.Line(geo, lineMat));
});
scene.add(new THREE.AmbientLight(0xffffff, 0.6));
const dl = new THREE.DirectionalLight(0xffffff, 0.8);
dl.position.set(3, 5, 3);
scene.add(dl);
const stars = new THREE.BufferGeometry();
const sp = [];
for (let i = 0; i < 600; i++){ sp.push((Math.random()-0.5)*10, (Math.random()-0.5)*10, (Math.random()-0.5)*10); }
stars.setAttribute('position', new THREE.Float32BufferAttribute(sp, 3));
scene.add(new THREE.Points(stars, new THREE.PointsMaterial({color:0x334455, size:0.02})));
const legend = {material:'材料', struct:'构件', component:'组件', other:'其他'};
const colors = {material:'#ff5555', struct:'#5588ff', component:'#55cc55', other:'#aaaaaa'};
document.getElementById('legend').innerHTML = Object.keys(colors).map(k => '<span style="color:'+colors[k]+'">●</span> '+legend[k]).join('&nbsp;&nbsp;&nbsp;');
function anim(){
  requestAnimationFrame(anim);
  controls.update();
  renderer.render(scene, camera);
  labelRenderer.render(scene, camera);
}
anim();
addEventListener('resize', () => {
  camera.aspect = innerWidth/innerHeight; camera.updateProjectionMatrix();
  renderer.setSize(innerWidth, innerHeight); labelRenderer.setSize(innerWidth, innerHeight);
});
</script></body></html>'''
