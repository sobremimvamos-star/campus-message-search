/**
 * 可视化选择器 —— 注入 iframe 的那段脚本。
 *
 * =====================================================================
 * 为什么用 iframe
 * =====================================================================
 *
 * 直接把目标页面的 HTML 塞进当前文档，它的 <style> 会**污染整个应用**：
 * 公文通的样式表里有 `ul{...}` `div{...}` 这种全局选择器，
 * 一注入就会把收件箱的排版全搞乱。
 *
 * iframe 天然隔离样式，所以必须用。
 *
 * =====================================================================
 * 为什么 sandbox 只给 allow-scripts（不给 allow-same-origin）
 * =====================================================================
 *
 * 目标页面的 HTML 来自外部，属于**不可信内容**。
 * 给了 allow-same-origin，iframe 里的脚本就能访问父窗口的 DOM
 * （比如读走 API Key 所在的设置页）。
 *
 * 只给 allow-scripts：脚本能跑（我们的点选脚本需要），
 * 但 iframe 是 opaque origin，够不到父窗口 ——
 * 只能通过 postMessage 往外传消息。
 *
 * 另外注入前会**删掉所有 <script> 和 on* 属性**，
 * 所以实际运行的只有这段脚本。
 */

/** 从 HTML 里剔掉会执行的东西。 */
export function sanitizeHtml(html) {
  if (!html) return ''
  let out = String(html)

  // <script> / <iframe> / <object> / <embed> / <link rel=preload>
  out = out.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '')
  out = out.replace(/<script\b[^>]*\/?>/gi, '')
  out = out.replace(/<iframe\b[^>]*>[\s\S]*?<\/iframe>/gi, '')
  out = out.replace(/<iframe\b[^>]*\/?>/gi, '')
  out = out.replace(/<object\b[^>]*>[\s\S]*?<\/object>/gi, '')
  out = out.replace(/<embed\b[^>]*\/?>/gi, '')
  out = out.replace(/<meta\b[^>]*http-equiv=["']?refresh[^>]*>/gi, '')

  // 内联事件处理器：onclick="..." / onload='...'
  out = out.replace(/\son[a-z]+\s*=\s*"[^"]*"/gi, '')
  out = out.replace(/\son[a-z]+\s*=\s*'[^']*'/gi, '')
  out = out.replace(/\son[a-z]+\s*=\s*[^\s>]+/gi, '')

  return out
}

/**
 * 注入到 iframe 里的脚本。
 *
 * 与外层约定两种"点选模式"：
 *   structure —— 点一个列表行，算出「容器 + 条目」选择器
 *   field     —— 点行内的某个元素，算出它相对「条目」的路径
 *
 * 结果通过 postMessage 回传，父窗口不直接读 iframe 的 DOM
 * （sandbox 没给 allow-same-origin，也读不到）。
 */
const PICKER_SCRIPT = String.raw`
(function () {
  var itemSel = '';
  var field = '';

  function post(msg) {
    try { parent.postMessage(msg, '*'); } catch (e) {}
  }

  /* ---------- 选择器生成 ---------- */
  function tagOf(el) { return (el.tagName || '').toLowerCase(); }

  function classList(el) {
    return Array.prototype.slice.call(el.classList || []).filter(Boolean);
  }

  function selfSel(el) {
    var cls = classList(el);
    return tagOf(el) + (cls.length ? '.' + cls.join('.') : '');
  }

  function sameClassSet(a, b) {
    var ca = classList(a).sort().join('|');
    var cb = classList(b).sort().join('|');
    return ca === cb;
  }

  /** 同辈里与 el 结构相同的那些元素。 */
  function siblingGroup(el) {
    var p = el.parentElement;
    if (!p) return { parent: null, members: [el] };
    var members = Array.prototype.filter.call(p.children, function (k) {
      return k.tagName === el.tagName && sameClassSet(k, el);
    });
    if (members.length === 0) members = [el];
    return { parent: p, members: members };
  }

  /** 一组元素的公共 class 选择器（绝不使用 id）。 */
  function groupSel(members) {
    if (!members.length) return '*';
    var tag = tagOf(members[0]);
    var common = null;
    members.forEach(function (m) {
      var cs = classList(m);
      common = common === null ? cs : common.filter(function (c) { return cs.indexOf(c) >= 0; });
    });
    common = (common || []).slice().sort();
    return tag + (common.length ? '.' + common.join('.') : '');
  }

  /** 从 root 到 el 的路径，尽量短且唯一。 */
  function pathFrom(root, el) {
    var parts = [];
    var node = el;
    var depth = 0;
    while (node && node !== root && depth < 6) {
      parts.unshift(selfSel(node));
      node = node.parentElement;
      depth++;
    }
    if (!parts.length) return selfSel(el);

    // 从最短的尾部开始试，够唯一就用
    for (var start = 0; start < parts.length; start++) {
      var cand = parts.slice(start).join(' ');
      try {
        var found = root.querySelectorAll(cand);
        if (found.length === 1 && found[0] === el) return cand;
      } catch (e) {}
    }
    return parts.join(' ');
  }

  /* ---------- 高亮框 ---------- */
  var box = document.createElement('div');
  box.setAttribute('data-picker-ui', '1');
  box.style.cssText = [
    'position:fixed', 'pointer-events:none', 'z-index:2147483647',
    'border:2px solid #5b5bd6', 'background:rgba(91,91,214,.13)',
    'border-radius:3px', 'transition:all .05s ease-out', 'display:none'
  ].join(';');
  document.documentElement.appendChild(box);

  function showBox(el) {
    var r = el.getBoundingClientRect();
    box.style.display = 'block';
    box.style.left = r.left + 'px';
    box.style.top = r.top + 'px';
    box.style.width = r.width + 'px';
    box.style.height = r.height + 'px';
  }
  function hideBox() { box.style.display = 'none'; }

  /* ---------- 事件 ---------- */
  document.addEventListener('mouseover', function (e) {
    var el = e.target;
    if (!el || el.nodeType !== 1 || el === box) return;
    if (el.getAttribute && el.getAttribute('data-picker-ui')) return;
    showBox(el);
  }, true);

  document.addEventListener('scroll', function () { hideBox(); }, true);

  document.addEventListener('click', function (e) {
    var el = e.target;
    if (!el || el.nodeType !== 1) return;
    e.preventDefault();
    e.stopPropagation();

    var label = (el.getAttribute('title') || el.textContent || '')
      .replace(/\s+/g, ' ').trim().slice(0, 80);

    if (field === 'container' || field === 'item') {
      var g = siblingGroup(el);
      post({
        type: 'pick',
        mode: 'structure',
        container: g.parent ? selfSel(g.parent) : '',
        item: groupSel(g.members),
        count: g.members.length,
        tag: tagOf(el),
        text: label
      });
    } else {
      // 找最近的、匹配当前条目选择器的祖先
      var root = el;
      var found = null;
      if (itemSel) {
        var node = el;
        while (node && node !== document.body) {
          try { if (node.matches && node.matches(itemSel)) { found = node; break; } } catch (e) {}
          node = node.parentElement;
        }
      }
      if (!found) found = el.parentElement || el;
      post({
        type: 'pick',
        mode: 'field',
        field: field,
        selector: pathFrom(found, el),
        tag: tagOf(el),
        text: label
      });
    }

    hideBox();
  }, true);

  window.addEventListener('message', function (e) {
    var d = e.data || {};
    if (d.type === 'config') {
      itemSel = d.item || '';
      field = d.field || '';
    }
  });

  post({ type: 'ready' });
})();
`

/**
 * 生成 iframe 的 srcdoc。
 *
 * @param {string} rawHtml 用户粘贴或抓来的原始 HTML
 */
export function buildSrcdoc(rawHtml) {
  const clean = sanitizeHtml(rawHtml)
  const script = `<script>${PICKER_SCRIPT}</script>`

  // 尽量插在 </body> 前；没有的话直接追加
  if (/<\/body>/i.test(clean)) {
    return clean.replace(/<\/body>/i, `${script}</body>`)
  }
  return clean + script
}
