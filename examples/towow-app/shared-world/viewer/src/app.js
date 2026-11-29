import * as THREE from 'three';

const EMBEDDED = window.__WORLD_DATA__ || { frames: [] };
const QUERY = new URLSearchParams(location.search);
const LIVE_MODE = QUERY.get('live') === '1' && /^https?:$/.test(location.protocol);
const STATUS = {
  needs_info: { label: '待补信息', color: '#d79a4f', priority: 5 },
  ready: { label: '已成案', color: '#328d79', priority: 4 },
  blocked: { label: '已停止', color: '#d25b50', priority: 7 },
  withdrawn: { label: '已撤回', color: '#7c8582', priority: 8 },
  matching: { label: '继续匹配', color: '#668ea0', priority: 3 },
  draft: { label: '草案', color: '#7894a3', priority: 2 },
  empty: { label: '等待', color: '#72827c', priority: 0 },
};
const ACTION_LABEL = {
  member_join: '成员加入',
  information_requested: '请求补充',
  information_supplied: '补充信息',
  proposal_formed: '形成方案',
  plan_drafted: '草案生成',
  plan_ready: '方案成案',
  proposal_blocked: '方案停止',
  plan_removed: '方案撤回',
  proposal_withdrawn: '方案撤回',
  information_withdrawn: '信息撤回',
  member_update: '成员信息更新',
  member_leave: '成员退出',
};
const SHAPE_LABEL = { pair: '双边协作', chain: '接力协作', request: '补充请求' };
const ACTION_KIND = {
  member_join: 'arrive',
  information_requested: 'waiting',
  information_supplied: 'arrive',
  proposal_formed: 'arrive',
  plan_drafted: 'drafted',
  plan_ready: 'arrive',
  proposal_blocked: 'stopped',
  plan_removed: 'stopped',
  proposal_withdrawn: 'withdrawn',
  information_withdrawn: 'withdrawn',
  member_leave: 'withdrawn',
  member_update: 'neutral',
};

const $ = (id) => document.getElementById(id);
const canvas = $('world');
const scene = new THREE.Scene();
scene.background = new THREE.Color('#6f999b');
scene.fog = new THREE.Fog('#6f999b', 100, 175);

const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
renderer.setSize(window.innerWidth, window.innerHeight, false);
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.12;
renderer.shadowMap.enabled = false;

const camera = new THREE.PerspectiveCamera(37, window.innerWidth / window.innerHeight, 0.1, 260);
const target = new THREE.Vector3(0, -0.18, 0);
let orbit = { theta: Math.PI * 0.23, phi: 0.93, radius: 51 };
const setCamera = () => {
  camera.position.set(
    target.x + orbit.radius * Math.sin(orbit.phi) * Math.sin(orbit.theta),
    target.y + orbit.radius * Math.cos(orbit.phi),
    target.z + orbit.radius * Math.sin(orbit.phi) * Math.cos(orbit.theta),
  );
  camera.lookAt(target);
};

scene.add(new THREE.HemisphereLight('#e8f4e7', '#50645f', 2.15));
const sun = new THREE.DirectionalLight('#fff0d3', 2.8);
sun.position.set(-35, 48, 26);
scene.add(sun);
const fill = new THREE.DirectionalLight('#9dd1d2', 0.75);
fill.position.set(42, 18, -35);
scene.add(fill);

const MAP = {
  centerX: 3,
  centerZ: 2.5,
  scaleX: 1.02,
  scaleZ: 1.02,
  radiusX: 22,
  radiusZ: 14.4,
};
const mapPoint = (loc) => new THREE.Vector3(
  ((Number(loc?.x) || 0) - MAP.centerX) * MAP.scaleX,
  0,
  ((Number(loc?.z) || 0) - MAP.centerZ) * MAP.scaleZ,
);
const groundAt = (loc) => {
  const p = mapPoint(loc);
  p.y = 0.34;
  return p;
};

function createTerrain() {
  const outer = new THREE.Mesh(
    new THREE.PlaneGeometry(240, 240),
    new THREE.MeshStandardMaterial({ color: '#285f68', roughness: 0.24, metalness: 0.12 }),
  );
  outer.rotation.x = -Math.PI / 2;
  outer.position.y = -1.48;
  scene.add(outer);

  const pool = new THREE.Mesh(
    new THREE.PlaneGeometry(74, 54, 1, 1),
    new THREE.MeshStandardMaterial({ color: '#36777b', roughness: 0.19, metalness: 0.14 }),
  );
  pool.rotation.x = -Math.PI / 2;
  pool.position.y = -1.35;
  scene.add(pool);

  // 水池边框与池面细线仅表达场景范围和水面，不对应业务关系。
  const borderPts = [
    new THREE.Vector3(-37, -1.26, -27), new THREE.Vector3(37, -1.26, -27),
    new THREE.Vector3(37, -1.26, 27), new THREE.Vector3(-37, -1.26, 27),
  ];
  const border = new THREE.LineLoop(
    new THREE.BufferGeometry().setFromPoints(borderPts),
    new THREE.LineBasicMaterial({ color: '#9dc4b8', transparent: true, opacity: 0.48 }),
  );
  scene.add(border);
  const rippleMat = new THREE.LineBasicMaterial({ color: '#8fb8ae', transparent: true, opacity: 0.14 });
  for (const z of [-18, -12, -6, 0, 6, 12, 18]) {
    const line = new THREE.Line(
      new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(-31, -1.27, z), new THREE.Vector3(31, -1.27, z)]),
      rippleMat,
    );
    scene.add(line);
  }
}

createTerrain();

const roots = {};
for (const key of ['places', 'relations', 'objects', 'members', 'actions']) {
  roots[key] = new THREE.Group();
  scene.add(roots[key]);
}

const disposeRoot = (root) => {
  const geometries = new Set(), materials = new Set(), textures = new Set();
  root.traverse((child) => {
    if (child.geometry) geometries.add(child.geometry);
    const m = child.material;
    if (Array.isArray(m)) m.forEach((part) => materials.add(part));
    else if (m) materials.add(m);
  });
  for (const material of materials) {
    if (material.map) textures.add(material.map);
    if (material.alphaMap) textures.add(material.alphaMap);
    material.dispose();
  }
  geometries.forEach((geometry) => geometry.dispose());
  textures.forEach((texture) => texture.dispose());
  while (root.children.length) root.remove(root.children[0]);
};

const statusInfo = (status) => STATUS[status] || { label: status || '状态未知', color: '#76847e', priority: 1 };
const idTail = (id) => String(id || '').replace(/^(action:|object:)/, '');
const stableHash = (text) => {
  let value = 2166136261;
  for (const ch of String(text || '')) value = Math.imul(value ^ ch.charCodeAt(0), 16777619);
  return value >>> 0;
};
const fallbackLoc = (value) => value?.location || { x: 0, z: 0, label: '未标注位置', place_id: 'unknown' };

function makeTextSprite(text, color = '#29413a', background = 'rgba(250,247,235,.92)', opts = {}) {
  const canvas2d = document.createElement('canvas');
  canvas2d.width = 768; canvas2d.height = 192;
  const ctx = canvas2d.getContext('2d');
  ctx.clearRect(0, 0, canvas2d.width, canvas2d.height);
  const w = opts.plain ? canvas2d.width : canvas2d.width - 24;
  const h = opts.plain ? canvas2d.height : canvas2d.height - 24;
  if (!opts.plain) {
    ctx.fillStyle = background;
    ctx.beginPath();
    ctx.roundRect(12, 12, w, h, 20);
    ctx.fill();
    ctx.strokeStyle = 'rgba(45,73,64,.17)';
    ctx.lineWidth = 2;
    ctx.stroke();
  }
  ctx.fillStyle = color;
  ctx.font = '600 58px "PingFang SC", "Hiragino Sans GB", sans-serif';
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.fillText(String(text || ''), canvas2d.width / 2, canvas2d.height / 2, canvas2d.width - 58);
  const texture = new THREE.CanvasTexture(canvas2d);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.minFilter = THREE.LinearFilter;
  const material = new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false, sizeAttenuation: true });
  const sprite = new THREE.Sprite(material);
  sprite.scale.set(opts.width || 7.6, opts.height || 1.9, 1);
  return sprite;
}

function placeBox(group, size, position, color, opts = {}) {
  const material = new THREE.MeshStandardMaterial({
    color, roughness: opts.roughness ?? 0.76, metalness: opts.metalness ?? 0,
    transparent: opts.transparent ?? false, opacity: opts.opacity ?? 1,
  });
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(size[0], size[1], size[2]), material);
  mesh.position.set(position[0], position[1], position[2]);
  if (opts.rotationY) mesh.rotation.y = opts.rotationY;
  group.add(mesh);
  return mesh;
}

function placePost(group, x, z, height, color = '#735d42') {
  const post = new THREE.Mesh(
    new THREE.CylinderGeometry(0.07, 0.1, height, 6),
    new THREE.MeshStandardMaterial({ color, roughness: 0.8 }),
  );
  post.position.set(x, 0.5 + height / 2, z);
  group.add(post);
}

function buildLandmark(group, loc) {
  const name = String(loc.label || '');
  const wall = new THREE.MeshStandardMaterial({ color: '#e6dcc4', roughness: 0.84 });
  const wood = new THREE.MeshStandardMaterial({ color: '#956844', roughness: 0.83 });
  const roof = new THREE.MeshStandardMaterial({ color: '#b56e4a', roughness: 0.72 });
  const glass = new THREE.MeshStandardMaterial({ color: '#8fbfc0', roughness: 0.22, metalness: 0.12 });

  if (name.includes('菜园')) {
    placeBox(group, [1.4, 0.95, 1.25], [-1.18, 1.03, -0.95], '#cbb58a');
    const shedRoof = new THREE.Mesh(new THREE.ConeGeometry(1.04, 0.72, 4), roof);
    shedRoof.position.set(-1.18, 1.83, -0.95); shedRoof.rotation.y = Math.PI / 4; group.add(shedRoof);
    for (let row = 0; row < 3; row++) {
      const z = 0.15 + row * 0.75;
      placeBox(group, [3.4, 0.16, 0.48], [0.7, 0.67, z], '#8d694d');
      for (let col = 0; col < 4; col++) {
        const crop = new THREE.Mesh(new THREE.SphereGeometry(0.2, 8, 6), new THREE.MeshStandardMaterial({ color: ['#688c55', '#89a563', '#789860'][col % 3], roughness: 0.9 }));
        crop.scale.y = 0.72; crop.position.set(-0.45 + col * 0.76, 0.91, z); group.add(crop);
      }
    }
  } else if (name.includes('餐厅')) {
    placeBox(group, [2.45, 1.55, 2.15], [0, 1.33, -0.3], wall);
    const roofGeo = new THREE.ConeGeometry(1.85, 1.1, 4);
    const roofMesh = new THREE.Mesh(roofGeo, roof);
    roofMesh.position.set(0, 2.65, -0.3); roofMesh.rotation.y = Math.PI / 4; group.add(roofMesh);
    placeBox(group, [2.9, 0.25, 0.24], [0, 1.54, 0.9], '#d29b60');
    placeBox(group, [0.6, 1.05, 0.12], [0.77, 1.05, 0.82], glass);
    for (const x of [-1.25, 1.25]) {
      const table = new THREE.Mesh(new THREE.CylinderGeometry(0.32, 0.32, 0.12, 12), wood);
      table.position.set(x, 0.78, 2.02); group.add(table);
      for (const dx of [-0.48, 0.48]) placeBox(group, [0.2, 0.35, 0.2], [x + dx, 0.65, 2.02], '#7d725d');
    }
  } else if (name.includes('活动场')) {
    const stage = new THREE.Mesh(new THREE.CylinderGeometry(1.72, 1.92, 0.3, 20), new THREE.MeshStandardMaterial({ color: '#d4b982', roughness: 0.85 }));
    stage.position.set(0, 0.65, -0.35); group.add(stage);
    for (const x of [-1.3, 1.3]) for (const z of [-1.55, 0.85]) placePost(group, x, z, 2.2, '#8b6945');
    placeBox(group, [3.35, 0.22, 3.15], [0, 2.7, -0.35], '#d3a36a');
    const seats = new THREE.Mesh(new THREE.TorusGeometry(2.2, 0.12, 6, 24, Math.PI), new THREE.MeshStandardMaterial({ color: '#718c7e', roughness: 0.9 }));
    seats.rotation.x = Math.PI / 2; seats.position.set(0, 0.68, -0.35); group.add(seats);
  } else if (name.includes('工作室')) {
    placeBox(group, [2.75, 1.55, 2.25], [0, 1.33, -0.2], '#d7d9cc');
    placeBox(group, [2.9, 0.18, 2.42], [0, 2.18, -0.2], '#638892');
    placeBox(group, [1.9, 0.78, 0.12], [0, 1.15, 0.96], glass);
    placeBox(group, [1.18, 0.13, 0.8], [-0.35, 0.85, -0.85], wood);
    const plan = new THREE.Mesh(new THREE.PlaneGeometry(0.98, 0.68), new THREE.MeshBasicMaterial({ color: '#e5d7b6', side: THREE.DoubleSide }));
    plan.rotation.x = -Math.PI / 2; plan.position.set(-0.35, 0.94, -0.85); group.add(plan);
    placeBox(group, [0.2, 1.0, 0.18], [1.0, 1.05, -0.75], '#a88c69');
  } else if (name.includes('配送')) {
    placeBox(group, [2.8, 1.65, 2.4], [0, 1.38, -0.35], '#d6cbb2');
    placeBox(group, [2.95, 0.23, 2.55], [0, 2.33, -0.35], '#718790');
    placeBox(group, [1.0, 1.2, 0.14], [0, 1.16, 0.89], '#6a5540');
    for (const [x, z, color] of [[-1.05, 1.7, '#b98650'], [0, 1.7, '#c59d68'], [1.05, 1.7, '#a9764e']]) {
      placeBox(group, [0.72, 0.65, 0.62], [x, 0.9, z], color);
      placeBox(group, [0.74, 0.045, 0.64], [x, 1.23, z], '#dfc897');
    }
  } else {
    placeBox(group, [2.1, 1.25, 1.9], [0, 1.18, -0.25], wall);
    const cap = new THREE.Mesh(new THREE.ConeGeometry(1.55, 0.8, 4), roof);
    cap.position.set(0, 2.2, -0.25); cap.rotation.y = Math.PI / 4; group.add(cap);
  }
}

function addPlaceMarker(loc, index, nearest) {
  const p = mapPoint(loc), group = new THREE.Group();
  group.position.set(p.x, -0.18, p.z);
  if (nearest) {
    const other = mapPoint(nearest);
    group.rotation.y = Math.atan2(other.x - p.x, other.z - p.z);
  } else group.rotation.y = (stableHash(loc.place_id || loc.label) % 628) / 100;

  const lower = new THREE.Mesh(new THREE.CylinderGeometry(3.35, 3.75, 0.78, 32), new THREE.MeshStandardMaterial({ color: '#b5a47e', roughness: 0.82 }));
  lower.position.y = 0.18; group.add(lower);
  const top = new THREE.Mesh(new THREE.CylinderGeometry(3.22, 3.4, 0.16, 32), new THREE.MeshStandardMaterial({ color: index % 2 ? '#d8c69f' : '#e0d1ad', roughness: 0.9 }));
  top.position.y = 0.65; group.add(top);

  const dock = new THREE.Mesh(new THREE.BoxGeometry(1.35, 0.27, 4.25), new THREE.MeshStandardMaterial({ color: '#9d7954', roughness: 0.82 }));
  dock.position.set(0, 0.37, 4.0); group.add(dock);
  for (const x of [-0.78, 0.78]) {
    for (const z of [2.7, 5.45]) placePost(group, x, z, 0.82, '#705b43');
  }
  placeBox(group, [1.8, 0.07, 3.5], [0, 0.53, 4.05], '#bf9a6b');

  buildLandmark(group, loc);
  const labelText = loc.label || loc.place_id || '地点';
  const label = makeTextSprite(labelText, '#31473e', 'rgba(250,247,235,.94)', { width: Math.max(5.0, Math.min(7.0, String(labelText).length * 0.5 + 2.2)), height: 1.3 });
  label.position.set(0, 4.15, -0.15);
  group.add(label);
  roots.places.add(group);
}

function makeHuman(member, index, samePlaceIndex = 0) {
  const pos = groundAt(fallbackLoc(member));
  const group = new THREE.Group();
  const angle = (stableHash(member.id) % 628) / 100;
  const radius = samePlaceIndex ? 0.36 + 0.28 * Math.floor(samePlaceIndex / 5) : 0;
  group.position.set(pos.x + Math.cos(angle) * radius, pos.y + 0.24, pos.z + Math.sin(angle) * radius);
  group.rotation.y = angle * 0.8;
  const present = member.present !== false;
  const tint = present ? ['#365f5c', '#a26645', '#628197', '#66865d', '#9a7554'][index % 5] : '#858c89';
  const bodyMat = new THREE.MeshStandardMaterial({ color: tint, roughness: 0.78, transparent: !present, opacity: present ? 1 : 0.42 });
  const body = new THREE.Mesh(new THREE.CapsuleGeometry(0.24, 0.53, 4, 8), bodyMat);
  body.position.y = 0.52;
  group.add(body);
  const head = new THREE.Mesh(new THREE.SphereGeometry(0.24, 12, 10), new THREE.MeshStandardMaterial({ color: '#dfba91', roughness: 0.76, transparent: !present, opacity: present ? 1 : 0.42 }));
  head.position.y = 1.16;
  group.add(head);
  const foot = new THREE.Mesh(new THREE.CylinderGeometry(0.43, 0.43, 0.08, 16), new THREE.MeshBasicMaterial({ color: present ? '#f4e8cd' : '#979d98', transparent: true, opacity: 0.72 }));
  foot.position.y = 0.05;
  group.add(foot);
  const label = makeTextSprite(member.name || member.id, present ? '#283f39' : '#66706c', present ? 'rgba(248,247,239,.9)' : 'rgba(228,230,223,.8)', { width: 4.7, height: 1.2 });
  label.position.set(0, 1.83, 0);
  group.add(label);
  group.userData.memberId = member.id;
  roots.members.add(group);
  return group.position.clone();
}

function proposalOffset(id) {
  const hash = stableHash(id);
  const angle = (hash % 360) * Math.PI / 180;
  return { x: Math.cos(angle) * 2.5, z: Math.sin(angle) * 2.5 };
}

function addObjectMarker(object, proposal) {
  const loc = fallbackLoc(object);
  const pos = groundAt(loc);
  const offset = proposalOffset(object.proposal_id || object.id);
  const status = object.status || proposal?.status || 'draft';
  const info = statusInfo(status);
  const shape = object.shape || proposal?.shape || 'pair';
  const group = new THREE.Group();
  group.position.set(pos.x + offset.x, pos.y, pos.z + offset.z);
  group.rotation.y = ((stableHash(object.id) % 628) / 100);

  const baseMat = new THREE.MeshStandardMaterial({ color: info.color, roughness: 0.75, transparent: ['withdrawn', 'blocked'].includes(status), opacity: status === 'withdrawn' ? 0.38 : 0.88 });
  const base = new THREE.Mesh(new THREE.CylinderGeometry(0.9, 1.08, 0.24, shape === 'chain' ? 6 : 12), baseMat);
  base.position.y = 0.18;
  group.add(base);

  if (status === 'ready') {
    const wallMat = new THREE.MeshStandardMaterial({ color: '#f0e3c3', roughness: 0.82 });
    const roofMat = new THREE.MeshStandardMaterial({ color: '#bf8550', roughness: 0.73, metalness: 0.06 });
    const core = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.72, 0.78), wallMat);
    core.position.y = 0.66;
    group.add(core);
    const roof = new THREE.Mesh(new THREE.ConeGeometry(0.76, 0.64, 4), roofMat);
    roof.rotation.y = Math.PI / 4;
    roof.position.y = 1.33;
    group.add(roof);
    const light = new THREE.Mesh(new THREE.SphereGeometry(0.16, 10, 8), new THREE.MeshBasicMaterial({ color: '#f8d596' }));
    light.position.set(0, 1.78, 0);
    group.add(light);
  } else if (status === 'needs_info') {
    const gateMat = new THREE.MeshStandardMaterial({ color: '#f0d7a1', roughness: 0.65 });
    for (const x of [-0.55, 0.55]) {
      const pillar = new THREE.Mesh(new THREE.BoxGeometry(0.11, 0.9, 0.11), gateMat);
      pillar.position.set(x, 0.72, 0);
      group.add(pillar);
    }
    const lintel = new THREE.Mesh(new THREE.BoxGeometry(1.22, 0.12, 0.14), gateMat);
    lintel.position.y = 1.19;
    group.add(lintel);
    const question = makeTextSprite('?', '#995e25', 'rgba(255,245,219,.96)', { width: 1.25, height: 1.25 });
    question.position.set(0.88, 1.48, 0);
    group.add(question);
  } else if (status === 'blocked' || status === 'withdrawn') {
    const markMat = new THREE.MeshStandardMaterial({ color: info.color, roughness: 0.6 });
    const bar = new THREE.Mesh(new THREE.BoxGeometry(1.5, 0.13, 0.17), markMat);
    bar.position.y = 0.93;
    group.add(bar);
    if (status === 'blocked') {
      const upright = new THREE.Mesh(new THREE.BoxGeometry(0.13, 0.9, 0.17), markMat);
      upright.position.y = 0.87;
      group.add(upright);
    }
  } else {
    const outline = new THREE.Mesh(new THREE.TorusGeometry(0.55, 0.07, 8, 24), new THREE.MeshStandardMaterial({ color: info.color, roughness: 0.55, emissive: info.color, emissiveIntensity: 0.12 }));
    outline.rotation.x = Math.PI / 2;
    outline.position.y = 0.72;
    group.add(outline);
    if (shape === 'chain') {
      for (let i = -1; i <= 1; i++) {
        const dot = new THREE.Mesh(new THREE.SphereGeometry(0.15, 10, 8), new THREE.MeshStandardMaterial({ color: '#d9ecdf' }));
        dot.position.set(i * 0.42, 0.67, 0);
        group.add(dot);
      }
    }
  }

  group.userData.objectId = object.id;
  group.userData.status = status;
  roots.objects.add(group);
}

function waterAnchor(loc, toward) {
  const p = mapPoint(loc);
  let dx = p.x, dz = p.z;
  if (toward) {
    const q = mapPoint(toward);
    dx = q.x - p.x; dz = q.z - p.z;
  }
  let length = Math.hypot(dx, dz);
  if (length < 0.1) { dx = p.x; dz = p.z; length = Math.hypot(dx, dz) || 1; }
  p.x += (dx / length) * 3.55;
  p.z += (dz / length) * 3.55;
  p.y = -1.29;
  return p;
}

function curveForAction(action, frame) {
  const actorIds = action.actors || [];
  const members = (frame.members || []).filter((m) => actorIds.includes(m.id) && m.location);
  const destinationLoc = action.location || { x: 0, z: 0 };
  let sourceLoc = destinationLoc;
  if (members.length) {
    sourceLoc = members.map((member) => ({ member, point: mapPoint(member.location) }))
      .sort((a, b) => b.point.distanceTo(mapPoint(destinationLoc)) - a.point.distanceTo(mapPoint(destinationLoc)))[0].member.location;
  }
  const source = waterAnchor(sourceLoc, destinationLoc);
  const destination = waterAnchor(destinationLoc, sourceLoc);
  if (mapPoint(sourceLoc).distanceTo(mapPoint(destinationLoc)) < 4.2) {
    return new THREE.QuadraticBezierCurve3(source, source.clone().add(new THREE.Vector3(0, 0.4, 0)), destination.clone());
  }
  const middle = source.clone().lerp(destination, 0.5);
  middle.y += 0.2;
  return new THREE.QuadraticBezierCurve3(source, middle, destination.clone());
}

function boatFor(color, type) {
  const group = new THREE.Group();
  const hullMaterial = new THREE.MeshStandardMaterial({ color: '#654a35', roughness: 0.69 });
  const hull = new THREE.Mesh(new THREE.BoxGeometry(0.95, 0.19, 0.48), hullMaterial);
  hull.position.y = 0.12;
  group.add(hull);
  const bow = new THREE.Mesh(new THREE.ConeGeometry(0.3, 0.48, 3), hullMaterial);
  bow.rotation.x = Math.PI / 2;
  bow.rotation.z = Math.PI;
  bow.position.set(0, 0.11, 0.48);
  group.add(bow);
  const mast = new THREE.Mesh(new THREE.CylinderGeometry(0.035, 0.04, 0.8, 6), new THREE.MeshStandardMaterial({ color: '#745a40' }));
  mast.position.set(0, 0.56, 0);
  group.add(mast);
  const shape = new THREE.Shape();
  shape.moveTo(0.03, 0.18); shape.lineTo(0.03, 0.9); shape.lineTo(0.58, 0.27); shape.lineTo(0.03, 0.18);
  const sail = new THREE.Mesh(new THREE.ShapeGeometry(shape), new THREE.MeshStandardMaterial({ color, side: THREE.DoubleSide, roughness: 0.61, emissive: color, emissiveIntensity: type === 'arrive' ? 0.07 : 0.02 }));
  sail.position.set(0, 0, -0.08);
  group.add(sail);
  return group;
}

function addRoute(curve, color, opacity = 0.35) {
  const line = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints(curve.getPoints(40)),
    new THREE.LineBasicMaterial({ color, transparent: true, opacity, depthWrite: false }),
  );
  roots.actions.add(line);
}

function actionSummary(actions) {
  // 所有动作逐条留在右侧清单；三维层合并同一方案在同一事件里的连续动作，避免重叠。
  const groups = new Map();
  for (const action of actions || []) {
    const key = action.proposal_id || [action.type, (action.actors || []).join(','), action.location?.place_id || ''].join(':');
    groups.set(key, action);
  }
  return [...groups.values()].slice(-9);
}

function actionTypeInfo(type) {
  const kind = ACTION_KIND[type] || 'neutral';
  const color = kind === 'arrive' ? '#60a48e'
    : kind === 'drafted' ? '#d39b52'
      : kind === 'waiting' ? '#d39b52'
        : kind === 'stopped' ? '#d45d50'
          : kind === 'withdrawn' ? '#858d8a'
            : '#698a99';
  const glyph = kind === 'waiting' ? '?' : kind === 'stopped' ? 'Ⅱ' : kind === 'withdrawn' ? '↶' : kind === 'drafted' ? '□' : kind === 'arrive' ? '↗' : '·';
  return { kind, color, glyph };
}

function addActionVisual(action, frame, index, animated) {
  const info = actionTypeInfo(action.type);
  const loc = action.location || { x: 0, z: 0, label: '未标注位置' };
  const destination = waterAnchor(loc);
  const curve = curveForAction(action, frame);
  const moving = curve.getLength() > 2 && ['arrive', 'drafted', 'stopped', 'withdrawn'].includes(info.kind);
  const group = moving ? boatFor(info.color, info.kind) : new THREE.Group();
  group.userData.actionId = action.id;
  group.userData.kind = info.kind;
  group.userData.curve = moving ? curve : null;
  group.userData.startedAt = performance.now() + index * 115;
  group.userData.duration = 1250;
  group.userData.animated = animated && moving;
  group.userData.endProgress = info.kind === 'stopped' ? 0.72 : info.kind === 'withdrawn' ? 0.18 : 1;

  if (!moving) {
    const marker = new THREE.Mesh(
      new THREE.OctahedronGeometry(0.3, 0),
      new THREE.MeshStandardMaterial({ color: info.color, roughness: 0.48, emissive: info.color, emissiveIntensity: 0.22 }),
    );
    marker.position.y = 0.62;
    group.add(marker);
    const ring = new THREE.Mesh(new THREE.TorusGeometry(0.47, 0.035, 6, 24), new THREE.MeshBasicMaterial({ color: info.color, transparent: true, opacity: 0.72 }));
    ring.rotation.x = Math.PI / 2; ring.position.y = 0.13;
    group.add(ring);
    const glyph = makeTextSprite(info.glyph, '#fff9e9', info.color, { width: 1.2, height: 1.2 });
    glyph.position.y = 1.18; group.add(glyph);
    group.position.copy(destination);
    group.position.y += 0.1;
  } else {
    addRoute(curve, info.color, info.kind === 'waiting' ? 0.2 : 0.37);
    const stopMat = new THREE.MeshStandardMaterial({ color: info.color, roughness: 0.6 });
    if (info.kind === 'stopped') {
      const stop = new THREE.Mesh(new THREE.BoxGeometry(1.6, 0.16, 0.16), stopMat);
      stop.position.copy(destination); stop.position.y += 0.7;
      roots.actions.add(stop);
    } else if (info.kind === 'withdrawn') {
      const marker = new THREE.Mesh(new THREE.TorusGeometry(0.72, 0.1, 8, 28), stopMat);
      marker.rotation.x = Math.PI / 2; marker.position.copy(destination); marker.position.y += 0.18;
      roots.actions.add(marker);
    } else if (info.kind === 'drafted') {
      const blueprint = new THREE.Mesh(new THREE.BoxGeometry(1.05, 0.06, 0.74), new THREE.MeshStandardMaterial({ color: '#f5ead4', roughness: 0.8 }));
      blueprint.position.copy(destination); blueprint.position.y += 0.36;
      roots.actions.add(blueprint);
    }
    group.position.copy(curve.getPoint(info.kind === 'stopped' ? 0.72 : info.kind === 'withdrawn' ? 0.18 : 1));
  }
  roots.actions.add(group);
}

function currentStatus(frame) {
  const proposals = frame.proposals || [];
  const actions = frame.actions || [];
  const last = [...actions].reverse().find((action) => ['proposal_withdrawn', 'proposal_blocked', 'plan_removed', 'plan_ready', 'plan_drafted', 'information_requested', 'information_supplied', 'proposal_formed'].includes(action.type));
  const linked = last?.proposal_id && proposals.find((p) => p.id === last.proposal_id);
  if (linked?.status) return linked.status;
  return proposals.map((proposal) => proposal.status)
    .sort((a, b) => (statusInfo(b).priority || 0) - (statusInfo(a).priority || 0))[0] || 'empty';
}

function emptyRow(parent, text) {
  const row = document.createElement('div');
  row.className = 'empty-list'; row.textContent = text; parent.append(row);
}

function renderMembers(frame) {
  const root = $('member-list');
  root.replaceChildren();
  const nameById = new Map();
  for (const member of frame.members || []) {
    nameById.set(member.id, member.name || member.id);
    const chip = document.createElement('div');
    chip.className = 'member-chip' + (member.present === false ? ' absent' : '');
    chip.dataset.memberId = member.id;
    const avatar = document.createElement('span'); avatar.className = 'member-avatar'; avatar.textContent = (member.name || member.id || '?').slice(0, 1);
    const text = document.createElement('span'); text.className = 'member-text';
    const name = document.createElement('span'); name.className = 'member-name'; name.textContent = member.name || member.id;
    const role = document.createElement('span'); role.className = 'member-role';
    role.textContent = (member.role || '成员') + ' · ' + (member.location?.label || '地点未标注') + (member.present === false ? ' · 已退出' : '');
    text.append(name, role); chip.append(avatar, text); root.append(chip);
  }
  if (!root.children.length) emptyRow(root, '当前没有成员');
  return nameById;
}

function renderProposals(frame, nameById) {
  const root = $('proposal-list');
  root.replaceChildren();
  const proposals = [...(frame.proposals || [])].sort((a, b) => (statusInfo(b.status).priority || 0) - (statusInfo(a.status).priority || 0));
  for (const proposal of proposals) {
    const info = statusInfo(proposal.status);
    const card = document.createElement('article');
    card.className = 'proposal-card'; card.dataset.proposalId = proposal.id; card.dataset.status = proposal.status || '';
    card.style.setProperty('--status-color', info.color);
    const title = document.createElement('div'); title.className = 'proposal-title'; title.textContent = proposal.title || proposal.id;
    const summary = document.createElement('div'); summary.className = 'proposal-summary'; summary.textContent = proposal.summary || '';
    const meta = document.createElement('div'); meta.className = 'proposal-meta';
    const members = document.createElement('span'); members.className = 'proposal-members';
    members.textContent = (proposal.members || []).map((id) => nameById.get(id) || id).join(' · ') || SHAPE_LABEL[proposal.shape] || '未标注成员';
    const state = document.createElement('span'); state.className = 'proposal-status'; state.textContent = info.label;
    meta.append(members, state);
    const detail = document.createElement('div'); detail.className = 'proposal-detail';
    const shape = SHAPE_LABEL[proposal.shape] || proposal.shape || '协作';
    detail.textContent = shape + ' · v' + (proposal.version ?? '—') + (proposal.cell_version == null ? '' : ' / 单元 ' + proposal.cell_version);
    card.append(title);
    if (summary.textContent) card.append(summary);
    card.append(meta, detail); root.append(card);
  }
  if (!root.children.length) emptyRow(root, '当前没有协作方案');
}

function renderActions(frame, nameById) {
  const root = $('action-list');
  root.replaceChildren();
  const actions = frame.actions || [];
  for (const action of actions) {
    const info = actionTypeInfo(action.type);
    const row = document.createElement('div');
    row.className = 'action-row'; row.dataset.actionId = action.id || '';
    row.style.setProperty('--status-color', info.color);
    const mark = document.createElement('span'); mark.className = 'action-mark'; mark.textContent = info.glyph;
    const label = document.createElement('span'); label.className = 'action-type';
    const actors = (action.actors || []).map((id) => nameById.get(id) || id).join('、');
    label.textContent = (ACTION_LABEL[action.type] || action.type || '状态变化') + (actors ? ' · ' + actors : '');
    const id = document.createElement('span'); id.className = 'action-id'; id.textContent = idTail(action.source_event_id || action.id);
    row.append(mark, label, id); root.append(row);
  }
  if (!root.children.length) emptyRow(root, '本条事件没有动作');
  $('action-section-count').textContent = actions.length + ' EVENTS';
}

function renderScene(frame, frameIndex, animated) {
  for (const root of Object.values(roots)) disposeRoot(root);
  const places = new Map();
  const register = (loc) => {
    if (!loc) return;
    const key = loc.place_id || loc.label || loc.x + ',' + loc.z;
    if (!places.has(key)) places.set(key, loc);
  };
  for (const member of frame.members || []) register(member.location);
  for (const object of frame.objects || []) register(object.location);
  for (const proposal of frame.proposals || []) register(proposal.location);
  for (const action of frame.actions || []) register(action.location);
  const placeList = [...places.values()];
  placeList.forEach((loc, index) => {
    const nearest = placeList
      .filter((candidate) => candidate !== loc)
      .sort((a, b) => Math.hypot(a.x - loc.x, a.z - loc.z) - Math.hypot(b.x - loc.x, b.z - loc.z))[0];
    addPlaceMarker(loc, index, nearest);
  });

  const proposalsById = new Map((frame.proposals || []).map((proposal) => [proposal.id, proposal]));
  for (const object of frame.objects || []) {
    const proposal = proposalsById.get(object.proposal_id);
    addObjectMarker(object, proposal);
  }

  const placeMemberCounter = new Map();
  for (const [index, member] of (frame.members || []).entries()) {
    const locKey = member.location?.place_id || member.location?.label || 'unknown';
    const order = placeMemberCounter.get(locKey) || 0;
    placeMemberCounter.set(locKey, order + 1);
    makeHuman(member, index, order);
  }

  const memberRecords = new Map((frame.members || []).map((member) => [member.id, member]));
  // 水面虚线来自 objects.members，表示参与关系；它不表示一次实际航行。
  for (const object of frame.objects || []) {
    const color = statusInfo(object.status).color;
    for (const memberId of object.members || []) {
      const member = memberRecords.get(memberId);
      if (!member?.location || !object.location) continue;
      const source = waterAnchor(member.location, object.location);
      const destination = waterAnchor(object.location, member.location);
      const middle = source.clone().lerp(destination, 0.5);
      middle.y = -0.76;
      const curve = new THREE.QuadraticBezierCurve3(source, middle, destination);
      const line = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints(curve.getPoints(22)),
        new THREE.LineDashedMaterial({ color, dashSize: 0.42, gapSize: 0.33, transparent: true, opacity: object.status === 'withdrawn' ? 0.17 : 0.38, depthWrite: false }),
      );
      line.computeLineDistances();
      roots.relations.add(line);
    }
  }

  const actions = actionSummary(frame.actions || []);
  actions.forEach((action, index) => addActionVisual(action, frame, index, animated));
  $('action-count').textContent = String((frame.actions || []).length);
  window.__sharedWorld.metrics.actionObjects = roots.actions.children.filter((node) => node.userData?.actionId).length;
}

let stateFrames = LIVE_MODE ? [] : Array.isArray(EMBEDDED.frames) ? [...EMBEDDED.frames] : [];
let currentIndex = -1;
let playing = false;
let playElapsed = 0;
let lastTime = performance.now();
let liveSource = null;

function updateTimelineLabels() {
  const host = $('timeline-labels');
  host.replaceChildren();
  if (!stateFrames.length) {
    const span = document.createElement('span'); span.textContent = LIVE_MODE ? '等待事件' : '没有帧'; host.append(span); return;
  }
  const count = Math.min(5, stateFrames.length);
  const positions = count === 1 ? [0] : Array.from({ length: count }, (_, i) => Math.round(i * (stateFrames.length - 1) / (count - 1)));
  for (const index of [...new Set(positions)]) {
    const span = document.createElement('span');
    span.textContent = stateFrames[index].label || stateFrames[index].event_id || String(index + 1);
    span.title = span.textContent;
    host.append(span);
  }
}

function renderFrame(frame, frameIndex, animated = false) {
  if (!frame) return;
  const id = frame.event_id || frame.id || 'frame-' + (frameIndex + 1);
  const status = currentStatus(frame);
  const info = statusInfo(status);
  const members = frame.members || [], proposals = frame.proposals || [], actions = frame.actions || [];
  const nameById = renderMembers(frame);
  renderProposals(frame, nameById);
  renderActions(frame, nameById);
  renderScene(frame, frameIndex, animated);

  const host = $('selected-event');
  host.dataset.eventId = id;
  host.dataset.version = frame.version == null ? '' : String(frame.version);
  host.dataset.status = status || 'empty';
  $('event-label').textContent = frame.label || id;
  $('event-id').textContent = id;
  $('event-version').textContent = frame.version == null ? '—' : String(frame.version);
  $('event-time').textContent = frame.time == null ? '—' : String(frame.time);
  $('event-phase').textContent = frame.phase || '状态帧';
  $('event-status').textContent = status || 'empty';
  $('event-status').title = info.label;
  $('event-status').setAttribute('aria-label', info.label);
  $('event-status').style.backgroundColor = info.color;
  $('member-count').textContent = String(members.filter((member) => member.present !== false).length);
  $('proposal-count').textContent = String(proposals.length);
  $('frame-count').textContent = String(frameIndex + 1).padStart(2, '0') + ' / ' + String(stateFrames.length).padStart(2, '0');
  $('timeline-caption').textContent = frame.label || id;
  $('timeline-position').textContent = (frameIndex + 1) + ' / ' + stateFrames.length;
  const range = $('timeline');
  range.max = String(Math.max(0, stateFrames.length - 1));
  range.value = String(frameIndex);
  updateTimelineLabels();
}

function showEmptyState(message) {
  currentIndex = -1;
  const host = $('selected-event');
  host.dataset.eventId = ''; host.dataset.version = ''; host.dataset.status = 'empty';
  $('event-label').textContent = message;
  $('event-id').textContent = '—'; $('event-version').textContent = '—'; $('event-time').textContent = '—';
  $('event-phase').textContent = LIVE_MODE ? '连接事件流' : '没有状态帧';
  $('event-status').textContent = LIVE_MODE ? '等待首帧' : '无数据';
  $('event-status').style.backgroundColor = STATUS.empty.color;
  $('member-count').textContent = '0'; $('proposal-count').textContent = '0'; $('action-count').textContent = '0';
  $('frame-count').textContent = '00 / 00'; $('timeline-caption').textContent = message; $('timeline-position').textContent = '0 / 0';
  $('timeline').max = '0'; $('timeline').value = '0';
  for (const root of Object.values(roots)) disposeRoot(root);
  $('member-list').replaceChildren(); $('proposal-list').replaceChildren(); $('action-list').replaceChildren();
  emptyRow($('member-list'), '等待状态数据');
  emptyRow($('proposal-list'), '等待状态数据');
  emptyRow($('action-list'), '等待状态数据');
  window.__sharedWorld.metrics.actionObjects = 0;
  updateTimelineLabels();
}

function selectFrame(index, animated = true) {
  if (!stateFrames.length) return;
  const next = Math.max(0, Math.min(stateFrames.length - 1, Number(index) || 0));
  const previous = currentIndex;
  currentIndex = next;
  renderFrame(stateFrames[next], next, animated && previous !== next);
}

function setPlaying(value) {
  playing = value;
  $('play-toggle').setAttribute('aria-label', playing ? '暂停' : '播放');
  $('play-icon').textContent = playing ? 'Ⅱ' : '▶';
  $('play-label').textContent = playing ? '暂停' : '播放';
  playElapsed = 0;
}

function appendLivePayload(payload) {
  if (payload?.frame && typeof payload.frame === 'object') payload = payload.frame;
  if (Array.isArray(payload?.frames)) {
    for (const frame of payload.frames) appendLivePayload(frame);
    return;
  }
  if (!payload || typeof payload !== 'object' || !payload.event_id) return;
  const last = stateFrames[stateFrames.length - 1];
  if (last?.event_id === payload.event_id && last?.version === payload.version) return;
  stateFrames.push(payload);
  selectFrame(stateFrames.length - 1, true);
}

function connectLive() {
  if (!LIVE_MODE) {
    $('connection-status').textContent = '离线重放';
    return;
  }
  $('connection-status').textContent = '连接中';
  if (stateFrames.length) showEmptyState('等待实时状态');
  liveSource = new EventSource('/events');
  liveSource.onopen = () => {
    $('connection-status').textContent = '实时连接';
    $('timeline-live').classList.add('connected');
  };
  liveSource.onmessage = (event) => {
    try { appendLivePayload(JSON.parse(event.data)); }
    catch (error) { $('connection-status').textContent = '事件数据错误'; console.error(error); }
  };
  liveSource.onerror = () => {
    $('connection-status').textContent = '重连中';
    $('timeline-live').classList.remove('connected');
  };
}

function resize() {
  const width = window.innerWidth, height = window.innerHeight;
  renderer.setSize(width, height, false);
  camera.aspect = width / height;
  camera.updateProjectionMatrix();
}

const pointer = { down: false, x: 0, y: 0 };
canvas.addEventListener('pointerdown', (event) => {
  if (event.button !== 0) return;
  pointer.down = true; pointer.x = event.clientX; pointer.y = event.clientY;
  canvas.setPointerCapture(event.pointerId);
});
canvas.addEventListener('pointermove', (event) => {
  if (!pointer.down) return;
  const dx = event.clientX - pointer.x, dy = event.clientY - pointer.y;
  pointer.x = event.clientX; pointer.y = event.clientY;
  orbit.theta -= dx * 0.006;
  orbit.phi = THREE.MathUtils.clamp(orbit.phi + dy * 0.004, 0.3, 1.4);
  setCamera();
});
canvas.addEventListener('pointerup', () => { pointer.down = false; });
canvas.addEventListener('pointercancel', () => { pointer.down = false; });
canvas.addEventListener('wheel', (event) => {
  event.preventDefault();
  orbit.radius = THREE.MathUtils.clamp(orbit.radius * (1 + Math.sign(event.deltaY) * 0.08), 36, 88);
  setCamera();
}, { passive: false });
canvas.addEventListener('dblclick', () => { orbit = { theta: Math.PI * 0.23, phi: 0.93, radius: 51 }; setCamera(); });
window.addEventListener('resize', resize);

$('previous-event').addEventListener('click', () => selectFrame(currentIndex - 1));
$('next-event').addEventListener('click', () => selectFrame(currentIndex + 1));
$('timeline').addEventListener('input', (event) => selectFrame(event.currentTarget.value));
$('play-toggle').addEventListener('click', () => setPlaying(!playing));
document.addEventListener('keydown', (event) => {
  if (event.code === 'Space' && !['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName)) {
    event.preventDefault(); setPlaying(!playing);
  } else if (event.key === 'ArrowRight') selectFrame(currentIndex + 1);
  else if (event.key === 'ArrowLeft') selectFrame(currentIndex - 1);
});

function animate(now) {
  requestAnimationFrame(animate);
  const dt = Math.min(80, now - lastTime); lastTime = now;
  if (playing && stateFrames.length) {
    playElapsed += dt;
    if (playElapsed >= 2100) {
      playElapsed = 0;
      if (currentIndex >= stateFrames.length - 1) selectFrame(0);
      else selectFrame(currentIndex + 1);
    }
  }
  for (const action of roots.actions.children) {
    const curve = action.userData.curve;
    if (!curve) continue;
    let t;
    if (action.userData.animated) {
      const raw = (now - action.userData.startedAt) / action.userData.duration;
      t = raw <= 0 ? 0 : THREE.MathUtils.clamp(raw, 0, 1);
      t = t * t * (3 - 2 * t);
      t *= action.userData.endProgress;
      if (raw >= 1) action.userData.animated = false;
    } else t = action.userData.endProgress;
    const point = curve.getPoint(t);
    action.position.copy(point);
    const tangent = curve.getTangent(Math.min(0.999, Math.max(0.001, t)));
    action.rotation.y = Math.atan2(tangent.x, tangent.z);
    action.position.y += 0.08 + Math.sin(now * 0.0018 + stableHash(action.userData.actionId) % 10) * 0.08;
  }
  renderer.render(scene, camera);
}

setCamera();
window.__sharedWorld = {
  ready: true,
  renderer,
  metrics: { actionObjects: 0 },
  scene,
  get frameCount() { return stateFrames.length; },
  get selectedFrame() { return currentIndex; },
  selectFrame,
};

if (LIVE_MODE) {
  $('source-note').textContent = '真实事件流 · 合成场景坐标';
  showEmptyState('等待第一条实时状态');
  connectLive();
} else {
  const source = EMBEDDED.fixture_label || EMBEDDED.provenance?.coordinates || '真实事件状态 · 合成场景坐标';
  $('source-note').textContent = source;
  if (stateFrames.length) selectFrame(0, false);
  else showEmptyState('没有状态帧');
}
requestAnimationFrame(animate);
