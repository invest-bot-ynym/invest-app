// 「答えを保存する」のボタン（作り直し③ 設計 9 章）。クリップボードの回答を欄に入れて、そのまま保存する。
// 読めるのは HTTPS か localhost だけ。読めないときは文で案内し、欄を開いて手で貼って保存できるようにする。
// 保存してよいか（本文そのもの・別の本文への回答ではないか）は、送った先で確かめる。
// 保存する社の選び分け（data-pick と data-panel）も、ここで切り替える。
(function () {
  "use strict";
  var NG = "! 貼り付けを許可するか、下の欄に長押しで貼ってください";
  var EMPTY = "! コピーした答えがありません。AI の答えをコピーしてから押してください";
  function pick(button) {
    var box = button.closest(".answers");
    var service = button.getAttribute("data-pick");
    box.querySelectorAll("[data-pick]").forEach(function (other) {
      var on = other === button;
      other.classList.toggle("is-on", on);
      other.setAttribute("aria-pressed", on ? "true" : "false");
    });
    box.querySelectorAll("[data-panel]").forEach(function (panel) {
      panel.classList.toggle("is-on", panel.getAttribute("data-panel") === service);
    });
  }
  document.addEventListener("click", function (event) {
    var picked = event.target.closest("[data-pick]");
    if (picked) { pick(picked); return; }
    var button = event.target.closest("[data-paste-target]");
    if (!button) { return; }
    var textarea = document.getElementById(button.getAttribute("data-paste-target"));
    var result = document.getElementById(button.getAttribute("data-paste-result"));
    if (!textarea || !textarea.form || !result) { return; }
    var show = function (text) {
      result.textContent = text;
      result.classList.toggle("prompt-copy__result--ng", text !== "");
    };
    var failed = function () {
      var details = textarea.closest("details");
      if (details) { details.open = true; }
      show(NG);
    };
    if (!navigator.clipboard || !navigator.clipboard.readText) { failed(); return; }
    navigator.clipboard.readText().then(function (text) {
      if (!text.trim()) { show(EMPTY); return; }
      show("");
      textarea.value = text;
      textarea.form.requestSubmit();
    }, failed);
  });
})();
