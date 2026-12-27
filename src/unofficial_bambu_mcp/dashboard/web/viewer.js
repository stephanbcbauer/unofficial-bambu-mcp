// 3D view of a build plate, plain WebGL. Drag an object to move it, drag elsewhere to turn, right or shift drag to pan.
const VS = `attribute vec3 p; attribute vec3 n; attribute float s;
uniform mat4 m; uniform vec3 off; uniform vec3 pal[16]; uniform vec3 eye; varying vec3 c; varying vec3 nn; varying vec3 v; varying vec3 l;
void main(){ vec3 w=p+off; l=vec3(-0.35,-0.3,eye.z<0.0?-0.9:0.9); gl_Position=m*vec4(w,1.0); int k=int(s+0.5); c=pal[0];
 for(int i=0;i<16;i++){ if(i==k) c=pal[i]; } nn=n; v=eye-w; }`;
const FS = `precision mediump float; varying vec3 c; varying vec3 nn; varying vec3 v; varying vec3 l; uniform vec4 tint; uniform float flat_;
void main(){ if(flat_>0.5){ gl_FragColor=tint; return; } vec3 n=normalize(nn); if(!gl_FrontFacing) n=-n;
 float d=0.4+0.46*max(dot(n,normalize(l)),0.0)+0.14*max(dot(n,normalize(v)),0.0);
 gl_FragColor=vec4(mix(c*d,tint.rgb,tint.a),1.0); }`;

const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const unit = (a) => { const l = Math.hypot(...a) || 1; return a.map((x) => x / l); };
const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
const FOV = Math.tan((32 * Math.PI) / 360);

export class Viewer {
  constructor(canvas, on) {
    this.canvas = canvas; this.on = on;
    this.gl = canvas.getContext("webgl", { antialias: true, alpha: true, premultipliedAlpha: false });
    if (!this.gl) throw new Error("WebGL ist in diesem Browser nicht verfügbar.");
    this.meshes = new Map(); this.objects = []; this.selected = null; this.bed = [256, 256]; this.height = 256;
    this.yaw = -Math.PI / 2; this.pitch = 0.62; this.dist = 560; this.target = [128, 128, 15];
    this.program(); this.lines(); this.input();
    new ResizeObserver(() => this.draw()).observe(canvas);
    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => this.draw());
  }

  program() {
    const gl = this.gl, pr = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, VS], [gl.FRAGMENT_SHADER, FS]]) {
      const sh = gl.createShader(type); gl.shaderSource(sh, src); gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh));
      gl.attachShader(pr, sh);
    }
    gl.linkProgram(pr); gl.useProgram(pr);
    this.a = Object.fromEntries(["p", "n", "s"].map((k) => [k, gl.getAttribLocation(pr, k)]));
    this.u = Object.fromEntries(["m", "off", "pal", "eye", "tint", "flat_"].map((k) => [k, gl.getUniformLocation(pr, k)]));
  }

  lines() {
    const gl = this.gl, [w, d] = this.bed, v = [];
    for (let x = 0; x <= w; x += 16) v.push(x, 0, 0, x, d, 0);
    for (let y = 0; y <= d; y += 16) v.push(0, y, 0, w, y, 0);
    this.grid = { buf: gl.createBuffer(), n: v.length / 3 };
    gl.bindBuffer(gl.ARRAY_BUFFER, this.grid.buf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(v), gl.STATIC_DRAW);
    const q = [0, 0, -0.3, w, 0, -0.3, w, d, -0.3, 0, 0, -0.3, w, d, -0.3, 0, d, -0.3];
    this.plate = { buf: gl.createBuffer(), n: 6 };
    gl.bindBuffer(gl.ARRAY_BUFFER, this.plate.buf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(q), gl.STATIC_DRAW);
  }

  setBed(w, d, h) {
    if (w === this.bed[0] && d === this.bed[1] && h === this.height) return;
    this.bed = [w, d]; this.height = h; this.lines(); this.home();
  }

  setMesh(key, buffer) {
    const gl = this.gl, n = new DataView(buffer).getUint32(0, true);
    const pos = new Float32Array(buffer, 4, n * 9), slots = new Uint8Array(buffer, 4 + n * 36, n);
    const nor = new Float32Array(n * 9), sl = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      const o = i * 9, a = pos.subarray(o, o + 3), e1 = sub(pos.subarray(o + 3, o + 6), a), e2 = sub(pos.subarray(o + 6, o + 9), a);
      const c = unit(cross(e1, e2));
      for (let k = 0; k < 3; k++) { nor.set(c, o + 3 * k); sl[i * 3 + k] = Math.min(slots[i] - 1, 15); }
    }
    const buf = (data) => { const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW); return b; };
    this.meshes.set(key, { pos, p: buf(pos), n: buf(nor), s: buf(sl), count: n * 3 });
  }

  // objects: [{id, mesh, at: [x, y], size, bad}]
  show(objects, colors) {
    this.objects = objects;
    this.pal = new Float32Array(48).fill(0.8);
    colors.slice(0, 16).forEach((c, i) => this.pal.set(rgb(c), i * 3));
    this.draw();
  }

  forget(used) {
    for (const [k, m] of this.meshes) if (!used.has(k)) { for (const b of [m.p, m.n, m.s]) this.gl.deleteBuffer(b); this.meshes.delete(k); }
  }

  home(from = "") {
    const [w, d] = this.bed;
    this.target = [w / 2, d / 2, from ? 0 : 15]; this.yaw = -Math.PI / 2; this.pitch = { top: 1.5705, bottom: -1.5705 }[from] ?? 0.62;
    const r = this.canvas.clientWidth / Math.max(1, this.canvas.clientHeight);
    this.dist = (Math.max(w / Math.min(r, 1.6), d * 0.9) / 2 / FOV) * 1.12; this.draw();
  }

  zoomTo(o) {
    this.target = [o.at[0], o.at[1], o.size[2] / 2]; this.dist = Math.max(20, (Math.hypot(...o.size) / 2 / FOV) * 1.25); this.draw();
  }

  camera() {
    const cp = Math.cos(this.pitch), back = [cp * Math.cos(this.yaw), cp * Math.sin(this.yaw), Math.sin(this.pitch)];
    const eye = this.target.map((t, i) => t + back[i] * this.dist), right = [-Math.sin(this.yaw), Math.cos(this.yaw), 0], up = cross(back, right);
    return { eye, back, right, up };
  }

  matrix(c) {
    const asp = this.canvas.width / this.canvas.height, f = 1 / FOV, near = Math.max(0.5, this.dist / 100), far = this.dist * 6 + 2000;
    const { right: r, up: u, back: b, eye: e } = c, A = (far + near) / (near - far), B = (2 * far * near) / (near - far);
    const x = -dot(r, e), y = -dot(u, e), z = -dot(b, e), g = f / asp;
    return new Float32Array([g * r[0], f * u[0], A * b[0], -b[0], g * r[1], f * u[1], A * b[1], -b[1], g * r[2], f * u[2], A * b[2], -b[2],
      g * x, f * y, A * z + B, -z]);
  }

  draw() { if (!this.raf) this.raf = requestAnimationFrame(() => { this.raf = 0; this.render(); }); }

  render() {
    const gl = this.gl, cv = this.canvas, dpr = Math.min(devicePixelRatio || 1, 2);
    const w = Math.round(cv.clientWidth * dpr), h = Math.round(cv.clientHeight * dpr);
    if (!w || !h) return;
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    const css = getComputedStyle(cv), col = (n) => rgb(css.getPropertyValue(n).trim()), c = this.camera();
    gl.viewport(0, 0, w, h); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); gl.enable(gl.DEPTH_TEST);
    gl.uniformMatrix4fv(this.u.m, false, this.matrix(c)); gl.uniform3fv(this.u.eye, c.eye); gl.uniform3fv(this.u.pal, this.pal || new Float32Array(48));
    const plain = (g, mode, color, off = [0, 0, 0]) => {
      gl.disableVertexAttribArray(this.a.n); gl.disableVertexAttribArray(this.a.s); gl.vertexAttrib3f(this.a.n, 0, 0, 1);
      gl.enableVertexAttribArray(this.a.p); gl.bindBuffer(gl.ARRAY_BUFFER, g.buf); gl.vertexAttribPointer(this.a.p, 3, gl.FLOAT, false, 0, 0);
      gl.uniform1f(this.u.flat_, 1); gl.uniform3fv(this.u.off, off); gl.uniform4f(this.u.tint, ...color, 1); gl.drawArrays(mode, 0, g.n);
    };
    if (c.eye[2] > 0) plain(this.plate, gl.TRIANGLES, col("--bed"));
    plain(this.grid, gl.LINES, col("--grid"), [0, 0, c.eye[2] < 0 ? 0.1 : 0]);     // from below, behind the first layer
    gl.uniform1f(this.u.flat_, 0);
    for (const o of this.objects) {
      const m = this.meshes.get(o.mesh);
      if (!m) continue;
      for (const [name, size] of [["p", 3], ["n", 3], ["s", 1]]) {
        gl.enableVertexAttribArray(this.a[name]); gl.bindBuffer(gl.ARRAY_BUFFER, m[name]); gl.vertexAttribPointer(this.a[name], size, gl.FLOAT, false, 0, 0);
      }
      gl.uniform3f(this.u.off, o.at[0], o.at[1], 0);
      const bad = this.outside(o), sel = o.id === this.selected;
      gl.uniform4f(this.u.tint, ...(bad ? col("--bad") : col("--accent")), bad ? 0.55 : sel ? 0.38 : 0);
      gl.drawArrays(gl.TRIANGLES, 0, m.count);
    }
  }

  outside(o) {
    const [w, d] = this.bed, [sx, sy, sz] = o.size, e = 0.05;
    return o.at[0] - sx / 2 < -e || o.at[1] - sy / 2 < -e || o.at[0] + sx / 2 > w + e || o.at[1] + sy / 2 > d + e || sz > this.height + e;
  }

  ray(ev) {
    const r = this.canvas.getBoundingClientRect(), c = this.camera(), asp = r.width / r.height;
    const x = (((ev.clientX - r.left) / r.width) * 2 - 1) * FOV * asp, y = (1 - ((ev.clientY - r.top) / r.height) * 2) * FOV;
    return { o: c.eye, d: [0, 1, 2].map((i) => -c.back[i] + x * c.right[i] + y * c.up[i]) };
  }

  onPlane(ray, z) {
    const t = (z - ray.o[2]) / ray.d[2];              // seen from above or from below
    if (!(t > 0) || Math.abs(ray.d[2]) < 1e-4) return null;
    return [ray.o[0] + t * ray.d[0], ray.o[1] + t * ray.d[1]];
  }

  pick(ray) {
    let best = null, bt = Infinity;
    for (const ob of this.objects) {
      const m = this.meshes.get(ob.mesh);
      if (!m) continue;
      const o = [ray.o[0] - ob.at[0], ray.o[1] - ob.at[1], ray.o[2]], d = ray.d;
      let t0 = 0, t1 = Infinity;                       // the box first
      for (let i = 0; i < 3; i++) {
        const lo = i < 2 ? -ob.size[i] / 2 - 0.1 : -0.1, hi = i < 2 ? ob.size[i] / 2 + 0.1 : ob.size[2] + 0.1;
        const a = (lo - o[i]) / d[i], b = (hi - o[i]) / d[i];
        t0 = Math.max(t0, Math.min(a, b)); t1 = Math.min(t1, Math.max(a, b));
      }
      if (t0 > t1 || t0 > bt) continue;
      const p = m.pos;
      for (let i = 0; i < p.length; i += 9) {
        const ax = p[i], ay = p[i + 1], az = p[i + 2], e1x = p[i + 3] - ax, e1y = p[i + 4] - ay, e1z = p[i + 5] - az;
        const e2x = p[i + 6] - ax, e2y = p[i + 7] - ay, e2z = p[i + 8] - az;
        const px = d[1] * e2z - d[2] * e2y, py = d[2] * e2x - d[0] * e2z, pz = d[0] * e2y - d[1] * e2x, det = e1x * px + e1y * py + e1z * pz;
        if (det > -1e-12 && det < 1e-12) continue;
        const tx = o[0] - ax, ty = o[1] - ay, tz = o[2] - az, u = (tx * px + ty * py + tz * pz) / det;
        if (u < 0 || u > 1) continue;
        const qx = ty * e1z - tz * e1y, qy = tz * e1x - tx * e1z, qz = tx * e1y - ty * e1x, v = (d[0] * qx + d[1] * qy + d[2] * qz) / det;
        if (v < 0 || u + v > 1) continue;
        const t = (e2x * qx + e2y * qy + e2z * qz) / det;
        if (t > 0 && t < bt) { bt = t; best = ob; }
      }
    }
    return best && { object: best, z: ray.o[2] + bt * ray.d[2] };
  }

  input() {
    const cv = this.canvas;
    let g = null;
    cv.addEventListener("contextmenu", (e) => e.preventDefault());
    cv.addEventListener("pointerdown", (e) => {
      cv.setPointerCapture(e.pointerId);
      const pan = e.button !== 0 || e.shiftKey, hit = pan ? null : this.pick(this.ray(e));
      g = { x: e.clientX, y: e.clientY, pan, moved: false, hit };
      if (hit) { g.start = this.onPlane(this.ray(e), hit.z); g.at = [...hit.object.at]; }
    });
    cv.addEventListener("pointermove", (e) => {
      if (!g) return;
      const dx = e.clientX - g.x, dy = e.clientY - g.y;
      if (!g.moved && Math.hypot(dx, dy) < 4) return;
      if (!g.moved && g.hit) { this.selected = g.hit.object.id; this.on.select(this.selected); }
      g.moved = true;
      if (g.hit && g.start) {
        const p = this.onPlane(this.ray(e), g.hit.z);
        if (p) g.hit.object.at = [g.at[0] + p[0] - g.start[0], g.at[1] + p[1] - g.start[1]];
      } else {
        g.x = e.clientX; g.y = e.clientY;
        if (g.pan) {
          const c = this.camera(), k = (2 * this.dist * FOV) / cv.clientHeight;
          this.target = this.target.map((t, i) => t - (dx * c.right[i] - dy * c.up[i]) * k);
        } else { this.yaw -= dx * 0.008; this.pitch = Math.max(-1.5705, Math.min(1.5705, this.pitch + dy * 0.008)); }
      }
      this.draw();
    });
    const end = (e) => {
      if (!g) return;
      const h = g; g = null;
      if (h.moved && h.hit) {
        if (e.type === "pointercancel") { h.hit.object.at = h.at; this.draw(); } else this.on.move(h.hit.object.id, h.hit.object.at);
      } else if (!h.moved && !h.pan) { this.selected = h.hit ? h.hit.object.id : null; this.on.select(this.selected); this.draw(); }
    };
    cv.addEventListener("pointerup", end); cv.addEventListener("pointercancel", end);
    cv.addEventListener("wheel", (e) => { e.preventDefault(); this.dist = Math.max(8, Math.min(3000, this.dist * Math.exp(e.deltaY * 0.0012))); this.draw(); }, { passive: false });
  }
}
