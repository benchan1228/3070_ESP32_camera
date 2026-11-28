'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const modulePath = path.join(__dirname, '..', 'members.js');

class FakeElement {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.textContent = '';
    this.className = '';
    this.id = '';
    this.hidden = false;
    this.disabled = false;
    this.attributes = {};
    this.classList = {
      classes: new Set(),
      add: (...c) => c.forEach((x) => this.classList.classes.add(x)),
      remove: (...c) => c.forEach((x) => this.classList.classes.delete(x)),
    };
  }
  append(...nodes) {
    this.children.push(...nodes);
  }
  replaceChildren(...nodes) {
    this.children = [...nodes];
  }
  setAttribute(k, v) {
    this.attributes[k] = v;
  }
  querySelector(sel) {
    if (sel === 'button') return this.find((n) => n.tag === 'button');
    if (sel === '.enroll-panel') return this.find((n) => n.className === 'enroll-panel');
    return null;
  }
  find(pred) {
    for (const c of this.children) {
      if (pred(c)) return c;
      if (c.find) {
        const hit = c.find(pred);
        if (hit) return hit;
      }
    }
    return null;
  }
  scrollIntoView() {}
  focus() {}
  set innerHTML(value) {
    throw new Error('Unsafe HTML sink: ' + value);
  }
}

function mountMembersHarness(apiHandler) {
  assert.ok(fs.existsSync(modulePath), 'Member UI implementation is missing');
  const source = fs.readFileSync(modulePath, 'utf8');
  const byId = new Map();
  const ensureId = (id) => {
    if (!byId.has(id)) {
      const el = new FakeElement('div');
      el.id = id;
      if (id === 'member-create') {
        const btn = new FakeElement('button');
        el.append(btn);
        el.reset = () => {};
        el.elements = { display_name: { value: '' } };
      }
      byId.set(id, el);
    }
    return byId.get(id);
  };
  [
    'members-message',
    'recognition-status',
    'member-count',
    'member-list',
    'family-events',
    'latest-face-check',
    'refresh-visits',
    'member-create',
    'refresh',
  ].forEach(ensureId);

  let readyResolve;
  const authReady = new Promise((r) => {
    readyResolve = r;
  });

  const document = {
    getElementById: (id) => byId.get(id) || ensureId(id),
    createElement: (tag) => new FakeElement(tag),
  };
  const windowObj = {
    authReady,
    addEventListener: () => {},
  };
  const context = vm.createContext({
    document,
    window: windowObj,
    URL: { createObjectURL: () => 'blob:mock', revokeObjectURL: () => {} },
    confirm: () => true,
    createImageBitmap: async () => ({ width: 640, height: 480, close() {} }),
    Uint8Array,
    Promise,
    Error,
    Number,
    Date,
    Set,
    Math,
    encodeURIComponent,
    fetch: async (url, opts) => apiHandler(url, opts),
  });
  vm.runInContext(source, context, { filename: modulePath });
  return { byId, readyResolve };
}

function walk(node, out = []) {
  out.push(node);
  for (const child of node.children || []) walk(child, out);
  return out;
}

test('member names render strictly via textContent and reflect server YuNet/SFace enrollment state', async () => {
  const dangerous = '<img src=x onerror=alert(1)>';
  const { byId, readyResolve } = mountMembersHarness(async (url) => {
    if (url === '/api/family/members') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          server_recognition_ready: true,
          worker_state: 'gpu_ready',
          members: [
            {
              id: 'm1',
              display_name: dangerous,
              enabled: 1,
              face_enrollment: { active: true, sample_count: 3 },
            },
          ],
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ items: [], latest_check: null }) };
  });

  readyResolve(true);
  await new Promise((r) => setTimeout(r, 20));

  assert.match(byId.get('recognition-status').textContent, /Photo enrollment ready/);
  assert.equal(byId.get('member-count').textContent, '(1)');
  const nodes = walk(byId.get('member-list'));
  assert.ok(nodes.some((n) => n.textContent === dangerous));
  assert.ok(nodes.some((n) => n.textContent === 'Face saved · 3 photos'));
  assert.equal(nodes.filter((n) => n.tag === 'img').length, 0);
});

test('recognised visit cards only allow strict same-origin photo URLs per outcome', async () => {
  const { byId, readyResolve } = mountMembersHarness(async (url) => {
    if (url === '/api/family/members') {
      return {
        ok: true,
        status: 200,
        json: async () => ({ server_recognition_ready: true, worker_state: 'gpu_ready', members: [] }),
      };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        latest_check: { status: 'confirmed', frames_checked: 5, frames_with_faces: 3 },
        items: [
          {
            id: 'visit-1',
            family_outcome: 'exempted',
            detected_at: '2026-11-21T12:00:00Z',
            family_members: [{ display_name: '<script>bad()</script>', frame_indices: [1, 2, 3] }],
            frames: [
              { photo_index: 1, photo_url: '/api/family/events/visit-1/photo?frame_index=1' },
              { photo_index: 2, photo_url: 'javascript:alert(1)' },
              { photo_index: 3, photo_url: '//evil.example/photo.jpg' },
            ],
          },
        ],
      }),
    };
  });

  readyResolve(true);
  await new Promise((r) => setTimeout(r, 20));

  const nodes = walk(byId.get('family-events'));
  assert.ok(nodes.some((n) => n.textContent === 'Family only · No alarm'));
  assert.ok(nodes.some((n) => n.textContent === '<script>bad()</script>'));
  const links = nodes.filter((n) => n.tag === 'a');
  assert.equal(links.length, 1);
  assert.equal(links[0].href, '/api/family/events/visit-1/photo?frame_index=1');
});
