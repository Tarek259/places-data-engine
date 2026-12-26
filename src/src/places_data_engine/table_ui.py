"""The Results table, made to behave like a table.

Server-rendered markup, then a small amount of vanilla JavaScript: sorting from
the column headings, resizable columns, a visible selection with arrow keys,
copy as TSV with or without headers, a context menu, and Cmd+F / Esc for the
search field. No framework, no build step, nothing that needs the network.

Nothing here changes what the table shows or how it looks in terms of colour
and density: it changes how it behaves.
"""

TABLE_CSS = """
:root{--row-alt:rgba(255,255,255,.025);--sel:rgba(124,196,255,.16);
      --focus:rgba(124,196,255,.55)}
body{user-select:none}
#results-table{width:100%;border-collapse:collapse;table-layout:fixed}
#results-table th{position:relative;cursor:default;user-select:none}
#results-table th[data-sort]{cursor:pointer}
#results-table th[data-sort]::after{content:"";display:none;width:0;height:0;
  margin-inline-start:.35rem;vertical-align:middle;border-left:4px solid transparent;
  border-right:4px solid transparent;border-top:5px solid currentColor;opacity:.85}
#results-table th[aria-sort]::after{display:inline-block}
#results-table th[aria-sort="ascending"]::after{transform:rotate(180deg)}
#results-table tbody tr:nth-child(even){background:var(--row-alt)}
#results-table tbody tr.sel{background:var(--sel)}
#results-table tbody tr.sel td:first-child{box-shadow:inset 3px 0 0 var(--focus)}
#results-table td{user-select:text;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#results-table:focus{outline:none}
#results-table:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.resizer{position:absolute;top:0;inset-inline-end:0;width:6px;height:100%;cursor:col-resize;
  user-select:none;touch-action:none}
.resizer:hover{background:var(--focus)}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
#row-menu{position:fixed;z-index:99;min-width:220px;padding:4px;border-radius:8px;
  background:#1d232c;border:1px solid #2b3340;box-shadow:0 8px 24px rgba(0,0,0,.45);
  font-size:.846rem}
#row-menu[hidden]{display:none}
#row-menu button{display:block;width:100%;text-align:start;padding:6px 10px;margin:0;
  background:none;border:0;border-radius:6px;color:#e8eaf0;font:inherit;cursor:pointer}
#row-menu button:hover{background:#2b3340}
#row-menu .sep{height:1px;margin:4px 2px;background:#2b3340}
"""

TABLE_JS = r"""
(function () {
  var table = document.getElementById('results-table');
  if (!table) { return; }
  var tbody = table.tBodies[0];
  var headers = Array.prototype.slice.call(table.tHead.rows[0].cells);
  var search = document.querySelector('input[name="q"]');

  function rows() { return Array.prototype.slice.call(tbody.rows); }

  // --- selection -----------------------------------------------------
  var selected = new Set();

  function paint() {
    rows().forEach(function (tr) {
      tr.classList.toggle('sel', selected.has(tr));
      tr.setAttribute('aria-selected', selected.has(tr) ? 'true' : 'false');
    });
  }

  function selectOnly(tr) { selected.clear(); if (tr) { selected.add(tr); } paint(); }

  tbody.addEventListener('click', function (e) {
    var tr = e.target.closest('tr');
    if (!tr) { return; }
    if (e.metaKey || e.ctrlKey) {
      if (selected.has(tr)) { selected.delete(tr); } else { selected.add(tr); }
      paint();
    } else if (e.shiftKey && selected.size) {
      var all = rows();
      var anchor = all.indexOf(Array.from(selected)[selected.size - 1]);
      var here = all.indexOf(tr);
      selected.clear();
      for (var i = Math.min(anchor, here); i <= Math.max(anchor, here); i++) { selected.add(all[i]); }
      paint();
    } else {
      selectOnly(tr);
    }
    table.focus();
  });

  // --- keyboard ------------------------------------------------------
  table.tabIndex = 0;
  table.addEventListener('keydown', function (e) {
    var all = rows();
    if (!all.length) { return; }
    var current = all.indexOf(Array.from(selected)[selected.size - 1]);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      var next = current < 0 ? 0 : current + (e.key === 'ArrowDown' ? 1 : -1);
      next = Math.max(0, Math.min(all.length - 1, next));
      selectOnly(all[next]);
      all[next].scrollIntoView({block: 'nearest'});
    } else if (e.key === 'Escape') {
      selected.clear(); paint();
    }
  });

  // --- copy ----------------------------------------------------------
  function cellText(tr) {
    return Array.prototype.map.call(tr.cells, function (td) {
      return (td.innerText || '').replace(/\s+/g, ' ').trim();
    });
  }

  function asTSV(withHeaders) {
    var out = [];
    if (withHeaders) {
      out.push(headers.map(function (th) { return th.innerText.trim(); }).join('\t'));
    }
    rows().forEach(function (tr) {
      if (selected.size && !selected.has(tr)) { return; }
      out.push(cellText(tr).join('\t'));
    });
    return out.join('\n');
  }

  function copy(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text);
      return;
    }
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } finally { document.body.removeChild(ta); }
  }

  document.addEventListener('keydown', function (e) {
    var meta = e.metaKey || e.ctrlKey;
    if (meta && e.key.toLowerCase() === 'c' && document.activeElement === table) {
      e.preventDefault();
      copy(asTSV(e.altKey));
    } else if (meta && e.key.toLowerCase() === 'f' && search) {
      e.preventDefault();
      search.focus();
      search.select();
    } else if (e.key === 'Escape' && document.activeElement === search) {
      search.value = '';
      filter('');
      table.focus();
    }
  });

  // --- sorting -------------------------------------------------------
  headers.forEach(function (th, index) {
    th.setAttribute('data-sort', String(index));
    th.addEventListener('click', function () {
      var dir = th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending';
      headers.forEach(function (other) { other.removeAttribute('aria-sort'); });
      th.setAttribute('aria-sort', dir);
      var all = rows();
      var numeric = all.every(function (tr) {
        return /^\s*-?[\d.,]+\s*$/.test(tr.cells[index].innerText.trim());
      });
      all.sort(function (a, b) {
        var x = a.cells[index].innerText.trim();
        var y = b.cells[index].innerText.trim();
        var cmp = numeric
          ? parseFloat(x.replace(/,/g, '')) - parseFloat(y.replace(/,/g, ''))
          : x.localeCompare(y, undefined, {numeric: true, sensitivity: 'base'});
        return dir === 'ascending' ? cmp : -cmp;
      });
      all.forEach(function (tr) { tbody.appendChild(tr); });
      paint();
    });

    // --- resizing ----------------------------------------------------
    var handle = document.createElement('div');
    handle.className = 'resizer';
    handle.setAttribute('aria-hidden', 'true');
    th.appendChild(handle);
    handle.addEventListener('pointerdown', function (event) {
      event.preventDefault();
      event.stopPropagation();
      var startX = event.clientX;
      var startW = th.getBoundingClientRect().width;
      handle.setPointerCapture(event.pointerId);
      function move(e2) {
        var w = Math.max(48, startW + (e2.clientX - startX));
        th.style.width = w + 'px';
      }
      function up() {
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', up);
      }
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', up);
    });
  });

  // --- search filters as you type ------------------------------------
  function filter(term) {
    term = (term || '').trim().toLowerCase();
    rows().forEach(function (tr) {
      tr.hidden = term !== '' && tr.innerText.toLowerCase().indexOf(term) < 0;
    });
  }
  if (search) {
    search.addEventListener('input', function () { filter(search.value); });
  }

  // --- context menu ---------------------------------------------------
  var menu = document.createElement('div');
  menu.id = 'row-menu';
  menu.hidden = true;
  menu.setAttribute('role', 'menu');
  menu.innerHTML =
    '<button data-act="copy">Copy</button>' +
    '<button data-act="copyh">Copy With Headers</button>' +
    '<div class="sep"></div>' +
    '<button data-act="all">Select All</button>' +
    '<button data-act="none">Deselect All</button>' +
    '<div class="sep"></div>' +
    '<button data-act="export">Export Selected (CSV)</button>' +
    '<button data-act="reveal">Reveal Data Folder</button>';
  document.body.appendChild(menu);

  function hideMenu() { menu.hidden = true; }

  tbody.addEventListener('contextmenu', function (e) {
    var tr = e.target.closest('tr');
    if (!tr) { return; }
    e.preventDefault();
    if (!selected.has(tr)) { selectOnly(tr); }
    var exportBtn = menu.querySelector('[data-act="export"]');
    if (exportBtn) { exportBtn.disabled = selected.size === 0; }
    var revealBtn = menu.querySelector('[data-act="reveal"]');
    if (revealBtn) {
      var bridge = window.pywebview && pywebview.api && pywebview.api.reveal_data_folder;
      revealBtn.hidden = !bridge;
    }
    menu.hidden = false;
    menu.style.left = Math.min(e.clientX, window.innerWidth - 240) + 'px';
    menu.style.top = Math.min(e.clientY, window.innerHeight - 200) + 'px';
  });

  menu.addEventListener('click', function (e) {
    var act = e.target.getAttribute('data-act');
    if (!act) { return; }
    if (act === 'copy') { copy(asTSV(false)); }
    if (act === 'copyh') { copy(asTSV(true)); }
    if (act === 'all') { selected.clear(); rows().forEach(function (tr) { selected.add(tr); }); paint(); }
    if (act === 'none') { selected.clear(); paint(); }
    if (act === 'export') {
      var ids = Array.from(selected).map(function (tr) {
        return tr.cells[tr.cells.length - 1].innerText.trim();
      });
      if (ids.length) {
        window.location.href = '/export?format=csv&ids=' + encodeURIComponent(ids.join(','));
      }
    }
    if (act === 'reveal') {
      if (window.pywebview && pywebview.api && pywebview.api.reveal_data_folder) {
        pywebview.api.reveal_data_folder();
      }
    }
    hideMenu();
  });

  document.addEventListener('click', hideMenu);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') { hideMenu(); } });
})();
"""
