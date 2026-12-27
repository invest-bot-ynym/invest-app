// プロンプト画面のコピーボタン（設計 2026-09-25 3-3）。このアプリで JS を使うのはここだけ。
// ① navigator.clipboard（HTTPS / localhost だけ）→ ② execCommand("copy")（HTTP の LAN 経由の本命）
// → ③ どちらも駄目なら文字で案内する。JS が無くても本文は見えている。
(function () {
  "use strict";
  var OK = "✓ コピーしました";
  var NG = "! コピーできません。下の本文を長押しして全選択してください";
  function show(result, text, ok) {
    result.textContent = text;
    result.classList.toggle("prompt-copy__result--ok", ok);
    result.classList.toggle("prompt-copy__result--ng", !ok);
  }
  function legacyCopy(textarea) {
    var wasReadOnly = textarea.readOnly;
    textarea.readOnly = false;               // iOS Safari は readonly だと選択できない
    textarea.focus();
    textarea.setSelectionRange(0, textarea.value.length);
    var done = false;
    try { done = document.execCommand("copy"); } catch (e) { done = false; }
    textarea.readOnly = wasReadOnly;
    textarea.blur();
    return done;
  }
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-copy-target]");
    if (!button) { return; }
    var textarea = document.getElementById(button.getAttribute("data-copy-target"));
    // 1 画面にボタンが複数あるときは、ボタンが結果を出す場所の id を持つ（無ければ画面に 1 つの欄）
    var resultId = button.getAttribute("data-copy-result");
    var result = resultId
      ? document.getElementById(resultId)
      : document.querySelector('[data-section="copy_result"]');
    if (!textarea || !result) { return; }
    var finish = function (ok) { show(result, ok ? OK : NG, ok); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(textarea.value).then(function () { finish(true); }, function () { finish(legacyCopy(textarea)); });
    } else {
      finish(legacyCopy(textarea));
    }
  });
})();
