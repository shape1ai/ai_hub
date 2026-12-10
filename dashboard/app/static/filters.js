// 篩選列：換專案或排序時直接重新查詢（不用 JavaScript 時按「查詢」也一樣）
(function () {
  document.querySelectorAll('select[data-autosubmit]').forEach(function (sel) {
    sel.addEventListener('change', function () {
      if (sel.form) sel.form.submit();
    });
  });
})();
