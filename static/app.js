// 체크리스트 진행 상태를 브라우저에만 저장합니다(서버 전송 없음).
(function () {
  var boxes = document.querySelectorAll('input[data-check]');
  if (!boxes.length) return;
  var KEY = 'rvr-checklist';
  var progress = document.getElementById('progress');
  var reset = document.getElementById('reset-checks');
  var state = {};
  try { state = JSON.parse(localStorage.getItem(KEY)) || {}; } catch (e) { state = {}; }

  function render() {
    var done = 0;
    boxes.forEach(function (b) { if (b.checked) done++; });
    progress.textContent = '확인 완료 ' + done + ' / ' + boxes.length;
    progress.hidden = false;
    reset.hidden = done === 0;
  }
  function save() {
    try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (e) { /* 저장 불가 시 무시 */ }
  }
  boxes.forEach(function (b) {
    b.checked = !!state[b.dataset.check];
    b.addEventListener('change', function () {
      state[b.dataset.check] = b.checked;
      save();
      render();
    });
  });
  reset.addEventListener('click', function () {
    state = {};
    boxes.forEach(function (b) { b.checked = false; });
    save();
    render();
  });
  render();
})();
