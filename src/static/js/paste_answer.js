// 「貼り付けて保存」のボタン（作り直し③ 設計 9 章）。クリップボードの回答を欄に入れて、そのまま保存する。
// 読めるのは HTTPS か localhost だけ。読めないときは文で案内し、下の欄に手で貼って保存できる。
// 保存してよいか（本文そのもの・別の本文への回答ではないか）は、送った先で確かめる。
(function () {
  "use strict";
  var NG = "! 貼り付けを許可するか、下の欄に長押しで貼ってください";
  var EMPTY = "! コピーした回答がありません。AI の回答をコピーしてから押してください";
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-paste-target]");
    if (!button) { return; }
    var textarea = document.getElementById(button.getAttribute("data-paste-target"));
    var result = document.getElementById(button.getAttribute("data-paste-result"));
    if (!textarea || !textarea.form || !result) { return; }
    var show = function (text) {
      result.textContent = text;
      result.classList.toggle("prompt-copy__result--ng", text !== "");
    };
    if (!navigator.clipboard || !navigator.clipboard.readText) { show(NG); return; }
    navigator.clipboard.readText().then(function (text) {
      if (!text.trim()) { show(EMPTY); return; }
      show("");
      textarea.value = text;
      textarea.form.requestSubmit();
    }, function () { show(NG); });
  });
})();
