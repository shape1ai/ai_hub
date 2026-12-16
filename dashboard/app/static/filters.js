// 篩選列：換專案或排序時直接重新查詢（不用 JavaScript 時按「查詢」也一樣）
(function () {
  document.querySelectorAll('select[data-autosubmit]').forEach(function (sel) {
    sel.addEventListener('change', function () {
      if (sel.form) sel.form.submit();
    });
  });
})();

// 依人：點「N 次」在滑鼠旁彈出小框，列出這個人用了哪些模型；點外面、按 Esc 或捲動就關閉
(function () {
  var open = null; // { btn, pop }

  function close() {
    if (!open) return;
    open.pop.hidden = true;
    open.btn.setAttribute('aria-expanded', 'false');
    open = null;
  }

  function place(pop, x, y) {
    var gap = 10, vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
    pop.style.left = '0px';
    pop.style.top = '0px';
    var w = pop.offsetWidth, h = pop.offsetHeight;
    var left = x + gap, top = y + gap;
    if (left + w > vw - 8) left = Math.max(8, x - gap - w);
    if (top + h > vh - 8) top = Math.max(8, y - gap - h);
    pop.style.left = left + 'px';
    pop.style.top = top + 'px';
  }

  document.querySelectorAll('button.count-pop').forEach(function (btn) {
    var pop = document.getElementById(btn.getAttribute('aria-controls'));
    if (!pop) return;
    document.body.appendChild(pop); // 移到最外層，才不會被卡片的 overflow 切掉
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      var wasOpen = open && open.pop === pop;
      close();
      if (wasOpen) return;
      pop.hidden = false;
      btn.setAttribute('aria-expanded', 'true');
      open = { btn: btn, pop: pop };
      var x = e.clientX, y = e.clientY;
      if (!x && !y) { // 鍵盤操作：放在按鈕下方
        var r = btn.getBoundingClientRect();
        x = r.left; y = r.bottom;
      }
      place(pop, x, y);
    });
    pop.addEventListener('click', function (e) { e.stopPropagation(); });
  });

  document.addEventListener('click', close);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && open) { var b = open.btn; close(); b.focus(); }
  });
  window.addEventListener('scroll', close, { passive: true });
  window.addEventListener('resize', close);
})();
